"""Backend-only interaction state, financial queries and private file delivery."""
from __future__ import annotations

import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock

from . import rpc, views
from .publishing import Publisher
from .web import SAFE_CODES, SlackError

LOG = logging.getLogger(__name__)


class Slack(Publisher):
    """The listener holds no writer credential or access to the financial collections."""

    def __init__(self, store):
        super().__init__(store)
        self.menu_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analytics-menu")
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="analytics-action")
        self._contexts = {}
        self._contexts_lock = Lock()

    def serve(self, socket_path):
        if self.enabled:
            return rpc.serve(socket_path, self.dispatch, self._expire)

    def _authorize(self, req):
        if (not self.enabled or req["team"] != self.team or not isinstance(req["user"], str)
                or not req["user"] or not self.store.authorized(req["team"], req["user"])):
            raise PermissionError("Access denied")

    def dispatch(self, req):
        op = req["op"]
        if op == "socket_error":
            # Never allow this process-level notification to relay user-supplied text.
            code = req.get("error")
            if code in SAFE_CODES or code in ("connection_error", "slack_error"):
                self.alert("Slack Socket Mode connection failed", {"method": "apps.connections.open", "error": code})
            return {"ok": True}
        self._authorize(req)
        if op == "check":
            self._lookup(req)
        elif op == "close":
            self._expire(closed=req)
        elif op == "open":
            # Slack's trigger expires in three seconds. File exports must not hold up new menus.
            self.menu_pool.submit(self._handle, req)
        elif op in ("action", "submit"):
            self.pool.submit(self._handle, req)
        else:
            raise ValueError("Invalid action")
        return {"ok": True}

    def _expire(self, closed=None):
        now = time.monotonic()
        with self._contexts_lock:
            for key, ctx in list(self._contexts.items()):
                if (ctx["expires"] <= now or (closed and ctx["user"] == closed["user"]
                                              and ctx["view"] == closed["view"])):
                    ctx["state"]["closed"].set()
                    del self._contexts[key]

    def _save(self, req, token, state):
        with self._contexts_lock:
            if state["closed"].is_set():
                return
            self._contexts[token] = {"user": req["user"], "view": req["view"], "expires": time.monotonic() + 900,
                                     "state": state}

    def _lookup(self, req, consume=False):
        # A single-use modal token also prevents retries from repeating a file send or account creation.
        with self._contexts_lock:
            ctx = self._contexts.get(req["token"])
            if (not ctx or ctx.get("consumed") or ctx["user"] != req["user"] or ctx["view"] != req["view"]
                    or ctx["expires"] <= time.monotonic()):
                raise PermissionError("Expired interaction")
            if consume:
                # Keep the running operation addressable until view_closed or completion.
                ctx["consumed"] = True
            return ctx["state"]

    def _update(self, req, view):
        kwargs = {"view_id": req["view"], "view": view}
        # A submission has already replaced the form with a loading view, changing its hash.
        if req["op"] == "action" and req.get("hash"):
            kwargs["hash"] = req["hash"]
        self.api.call("views.update", **kwargs, _before=lambda: self._authorize(req))

    def _handle(self, req):
        state = None
        try:
            self._authorize(req)
            token = secrets.token_urlsafe(24)
            if req["op"] == "open":
                response = self.api.call("views.open", trigger_id=req["trigger"], view=views.menu(token))
                req["view"] = response["view"]["id"]
                self._save(req, token, {"stage": "menu", "closed": Event()})
                return
            state = self._lookup(req, consume=True)
            view = self._build(req, state, token)
            if state["closed"].is_set():
                return
            self._update(req, view)
            if view["private_metadata"]:
                self._save(req, token, state)
        except PermissionError:
            # An expired context can never disclose the previous user's activity.
            self._failure(req, "This request expired or access changed. Open /analytics again.")
        except Exception as exc:
            if state and state["closed"].is_set():
                return
            LOG.error("Analytics action failed (%s)", type(exc).__name__)
            if isinstance(exc, SlackError) and exc.code in ("hash_conflict", "not_found", "view_not_found"):
                return
            self._failure(req, "Could not complete that request. Check your DM before retrying.")
        finally:
            if state is not None:
                with self._contexts_lock:
                    self._contexts.pop(req["token"], None)

    def _failure(self, req, message):
        if req.get("view"):
            try:
                self._update(req, views.notice(message))
            except Exception as exc:
                LOG.warning("Could not update private analytics view (%s)", type(exc).__name__)

    def _account(self, account_id):
        account = self.store.get(account_id)
        if not account or account["status"] != "active":
            raise ValueError("Account inactive")
        return account

    def _build(self, req, state, token):
        key, stage = req["action"], state["stage"]
        if req["op"] == "submit":
            if key != stage:
                raise ValueError("Wrong form")
            values, errors = views.parse(key, req["fields"])
            if errors:
                raise ValueError("Invalid form")
            if key == "add":
                self._authorize(req)
                account_id = self.store.add_account(values["kind"], values["name"], values.get("notes", ""), req["user"])
                return views.notice(f"Pending account created. Configure credentials on the host.\n"
                                    f"docker compose exec backend analytics accounts configure {account_id}")
            if key == "report":
                return self._files(req, values)
            account = self._account(values["account"])
            if key == "export":
                return self._files(req, values)
            # Freeze default dates so pagination and export still match across local midnight.
            state.update(stage="results", values=values, query=views.filters(values), cursors=[None])
            return self._page(token, state, account)

        if stage == "menu" and key in views.MENU:
            state["stage"] = key
            if key == "status":
                return self._status(token, state, 0)
            return views.form(key, token)
        if stage == "status" and key in ("prev", "next"):
            offset = state["offset"] + (10 if key == "next" else -10)
            return self._status(token, state, max(0, offset))
        if stage not in ("results", "detail"):
            raise ValueError("Unexpected button")
        values = state["values"]
        account = self._account(values["account"])
        if key == "detail" and stage == "results":
            index = int(req["value"])
            if not 0 <= index < len(state["rows"]):
                raise ValueError("Invalid result")
            state["stage"] = "detail"
            return views.detail(token, state["rows"][index])
        if key == "edit":
            state["stage"] = "search"
            return views.form("search", token, values, account)
        if key == "download":
            return self._files(req, values, query=state["query"])
        if key == "next" and state.get("next") is not None:
            state["cursors"].append(state["next"])
        elif key == "prev" and len(state["cursors"]) > 1:
            state["cursors"].pop()
        elif key != "back" or stage != "detail":
            raise ValueError("Invalid page")
        state["stage"] = "results"
        return self._page(token, state, account)

    def _page(self, token, state, account):
        rows, cursor = self.store.search(account["_id"], state["query"], state["cursors"][-1],
                                         cancelled=state["closed"].is_set)
        state.update(rows=rows, next=cursor)
        return views.results(token, account["name"], len(state["cursors"]), rows, cursor is not None, state["query"])

    def _status(self, token, state, offset):
        accounts = self.store.accounts(include_pending=True)
        state["offset"] = offset
        blocks = []
        for account in accounts[offset:offset + 10]:
            sync = account.get("lastSuccessfulSync") or "never"
            start, end = account.get("coverageStart"), account.get("coverageEnd")
            coverage = ", ".join(f"{a} through {b}" for a, b in account.get("coverage", []))
            if not coverage:
                coverage = f"{start} through {end}" if start and end else "unknown"
            failure = " · Latest sync failed" if account.get("lastFailure") else ""
            blocks.append(views.section(f"{account['name']} · {account['type']} · {account['status']}\n"
                                        f"Last successful sync {sync}{failure}\n{account['_id']}\nCoverage {coverage}"))
        controls = []
        if offset:
            controls.append(views.button("prev", "Previous"))
        if offset + 10 < len(accounts):
            controls.append(views.button("next", "Next"))
        if controls:
            blocks.append(views.actions(*controls))
        return views.modal("status", "Account Status", blocks or [views.section("No accounts yet.")], token)

    def _files(self, req, values, *, query=None):
        def check():
            self._authorize(req)
            if values.get("account"):
                self._account(values["account"])

        check()
        with TemporaryDirectory(prefix="analytics-") as folder:
            if "account" in values:
                paths = self.store.export(values["account"], query or views.filters(values), Path(folder),
                                          actor=req["user"])
            else:
                from analytics.reports import render

                formats = ("html", "pdf") if values["format"] == "both" else (values["format"],)
                paths = render(self.store, date.fromisoformat(values["start"]), date.fromisoformat(values["end"]),
                               formats, Path(folder))
            if not paths:
                return views.notice("No matching data to send.")
            dm = self.api.call("conversations.open", users=req["user"], _before=check)["channel"]["id"]
            if not dm.startswith("D"):
                raise ValueError("Not a private DM")
            for path in paths:
                self.api.upload(dm, path, check)
        return views.notice(f"Sent {len(paths)} file(s) to your private DM.")
