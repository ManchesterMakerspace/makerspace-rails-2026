"""Socket Mode ingress. Only this process receives the Slack app token."""
from __future__ import annotations

import logging
import os
import threading

from slack_sdk import WebClient
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.response import SocketModeResponse

from analytics.config import required

from . import rpc, views
from .web import Web

LOG = logging.getLogger(__name__)
DENIED = "Analytics requires a current Board or Admin link in this workspace."
UNAVAILABLE = "Analytics is temporarily unavailable. Open /analytics to retry."


def _fields(view):
    result = {}
    for key, block in view["state"]["values"].items():
        item = block[key]
        value = item.get("value")
        if value is None:
            value = item.get("selected_date") or (item.get("selected_option") or {}).get("value")
        result[key] = str(value) if value is not None else None
    return result


class Listener:
    def __init__(self, directory, socket_path):
        self.directory = directory
        self.socket_path = socket_path
        self.team = required("SLACK_TEAM_ID")

    def _send(self, req):
        if req["team"] != self.team:
            return False
        return rpc.request(self.socket_path, req, timeout=1.5).get("ok") is True

    def _options(self, query):
        matches = []
        for account in self.directory.find({"status": "active"}):
            label = f"{account['name']} · {account['type']}"
            if query.casefold() in label.casefold():
                matches.append(views.option(account["_id"], label))
                if len(matches) == 100:
                    break
        return matches

    def __call__(self, client, envelope):
        acked = False

        def ack(payload=None):
            nonlocal acked
            acked = True
            client.send_socket_mode_response(SocketModeResponse(envelope_id=envelope.envelope_id, payload=payload))

        body = envelope.payload
        try:
            if envelope.type == "slash_commands" and body.get("command") == "/analytics":
                ok = self._send({"op": "open", "user": body["user_id"], "team": body["team_id"],
                                 "trigger": body["trigger_id"]})
                ack(None if ok else {"response_type": "ephemeral", "text": DENIED})
                return
            if envelope.type != "interactive":
                ack()
                return
            view = body["view"]
            req = {"team": body["team"]["id"], "user": body["user"]["id"],
                   "view": view["id"], "token": view.get("private_metadata", "")}
            if body["type"] == "view_closed":
                ack()
                self._send({**req, "op": "close"})
            elif body["type"] == "block_suggestion":
                allowed = body["action_id"] == "account" and self._send({**req, "op": "check"})
                ack({"options": self._options(body.get("value", "")) if allowed else []})
            elif body["type"] == "block_actions":
                action = body["actions"][0]
                ack()
                self._send({**req, "op": "action", "action": action["action_id"],
                            "value": action.get("value"), "hash": view.get("hash")})
            elif body["type"] == "view_submission":
                key, fields = view["callback_id"], _fields(view)
                _, errors = views.parse(key, fields)
                if errors:
                    ack({"response_action": "errors", "errors": errors})
                    return
                if not self._send({**req, "op": "check"}):
                    ack({"response_action": "update", "view": views.notice("Session expired. Open /analytics again.")})
                    return
                # Send the loading view before the asynchronous worker can replace it.
                if key == "search":
                    pending = views.modal("searching", "Search Transactions",
                                          [views.section("Searching saved transactions… Close to cancel.")])
                else:
                    pending = views.notice("Working…")
                ack({"response_action": "update", "view": pending})
                self._send({**req, "op": "submit", "action": key, "fields": fields})
            else:
                ack()
        except Exception as exc:
            LOG.error("Slack interaction failed (%s)", type(exc).__name__)
            if not acked:
                if envelope.type == "slash_commands":
                    ack({"response_type": "ephemeral", "text": UNAVAILABLE})
                elif body.get("type") == "block_suggestion":
                    ack({"options": []})
                elif body.get("type") == "view_submission":
                    ack({"response_action": "update", "view": views.notice(UNAVAILABLE)})
                else:
                    ack()


def listen(directory, socket_path):
    if os.getenv("SLACK_ENABLED", "").lower() != "true":
        threading.Event().wait()
        return
    token = required("SLACK_APP_TOKEN")

    def connection_error(message, payload):
        try:
            rpc.request(socket_path, {"op": "socket_error", "error": payload["error"]})
        except OSError:
            LOG.error("Unable to pass Socket Mode error to backend")

    web = Web(token, connection_error)

    class ConnectionClient(WebClient):
        def apps_connections_open(self, *, app_token, **kwargs):
            return web.call("apps.connections.open")

    listener = Listener(directory, socket_path)
    socket = SocketModeClient(app_token=token, web_client=ConnectionClient())
    socket.socket_mode_request_listeners.append(listener)
    try:
        socket.connect()
        threading.Event().wait()
    finally:
        socket.close()
