"""Operator command line. Credentials must never appear in command arguments."""
import argparse
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

from . import providers
from .config import DATA, EASTERN, SOCKET, now, setup_logging
from .reconcile import decide, reconcile
from .reports import render
from .scheduler import capture, serve, sunday
from .slack import Slack, listen
from .store import TYPES, Store, directory
from .sync import backfill, check_capacity, report_error, sync, writer
from .vault import keygen


def dates(parser, required=False):
    parser.add_argument("--start", type=date.fromisoformat, required=required)
    parser.add_argument("--end", type=date.fromisoformat, required=required)


def parser():
    p = argparse.ArgumentParser(prog="analytics")
    commands = p.add_subparsers(dest="command", required=True)
    for command in ("backend", "listener", "init", "jobs", "status", "snapshot"):
        commands.add_parser(command)
    key = commands.add_parser("keys")
    key.add_argument("operation", choices=["generate", "verify", "rotate"])
    key.add_argument("path", nargs="?", type=Path)
    accts = commands.add_parser("accounts").add_subparsers(dest="operation", required=True)
    accts.add_parser("list")
    add = accts.add_parser("add")
    add.add_argument("type", choices=TYPES)
    add.add_argument("name")
    add.add_argument("--notes", default="")
    for name in ("configure", "test"):
        accts.add_parser(name).add_argument("account")
    commands.add_parser("sync").add_argument("--account")
    history = commands.add_parser("backfill")
    history.add_argument("--resume")
    history.add_argument("--account")
    history.add_argument("--all", action="store_true")
    dates(history)
    output = commands.add_parser("export")
    output.add_argument("format", choices=["csv"])
    output.add_argument("--account", required=True)
    output.add_argument("--all", action="store_true")
    output.add_argument("--output", type=Path, default=DATA / "exports", help="Destination directory")
    dates(output)
    report = commands.add_parser("report")
    report.add_argument("--format", choices=["html", "pdf", "both"], default="both")
    report.add_argument("--output", type=Path, default=DATA / "reports" / "custom")
    dates(report, True)
    rec = commands.add_parser("reconcile")
    rec.add_argument("operation", choices=["run", "review", "confirm", "reject", "undo"])
    rec.add_argument("id", nargs="?")
    slack = commands.add_parser("slack").add_subparsers(dest="operation", required=True)
    slack.add_parser("preview")
    recover = slack.add_parser("recover")
    recover.add_argument("--start", type=date.fromisoformat, required=True)
    recover.add_argument("--ts", required=True)
    return p


def configure(store, account, throttle):
    kind = account["type"]
    profiles = list(store.profiles.find({"type": kind, "environment": store.mode}, {"_id": 1}))
    print(f"Setting up {account['name']} ({kind}, {store.mode})")
    for row in profiles:
        print("Existing profile", row["_id"])
    label = input("Existing profile ID to reuse (empty for new credentials): ").strip()
    credentials = store.load_profile(label, kind) if label else {}
    profile = label or str(uuid4())
    data, selected = providers.configure(kind, store.mode, credentials, throttle)
    providers.validate({**account, "providerAccountId": selected}, data, throttle)
    store.activate(account, profile, selected, data)
    print("Validated and activated profile", profile)


def execute(store, slack, args):
    cmd = args.command
    if cmd == "backend":
        serve(store, slack)
    elif cmd == "keys":
        if args.operation == "rotate":
            if not args.path:
                raise ValueError("Supply the new key path")
            store.vault.rotate(args.path)
        else:
            store.vault.verify()
        print("Verified both data encryption keys")
    elif cmd == "accounts":
        throttle = providers.Throttle(store.db.cooldowns)
        if args.operation == "add":
            print(store.add_account(args.type, args.name, args.notes, "cli"))
        elif args.operation == "list":
            for account in store.accounts(True):
                print(account["_id"], account["type"], account["status"], account["name"],
                      account.get("credentialProfileId", ""), account.get("coverage", []))
        else:
            account = store.get(args.account)
            if args.operation == "test":
                providers.validate(account, store.load_profile(
                    account["credentialProfileId"], account["type"]), throttle)
                print("Provider connection verified")
            else:
                with writer():
                    configure(store, account, throttle)
    elif cmd == "sync":
        return int(bool(sync(store, slack, args.account)))
    elif cmd == "backfill":
        if args.resume and (args.start or args.end or args.all or args.account):
            raise ValueError("Use --resume alone")
        if not args.resume and not args.account:
            raise ValueError("Select an account")
        backfill(store, args.account, args.start, args.end, args.resume)
    elif cmd == "report":
        formats = ("html", "pdf") if args.format == "both" else (args.format,)
        print(*render(store, args.start, args.end, formats, args.output), sep="\n")
    elif cmd == "export":
        filters = {"all": True} if args.all else {"start": str(args.start), "end": str(args.end)}
        print(*store.export(args.account, filters, args.output), sep="\n")
    elif cmd == "snapshot":
        capture(store, now())
    elif cmd == "reconcile":
        if args.operation == "review":
            for row in store.db.reconciliations.find({"status": {"$ne": "inactive"}}):
                print(row["_id"], row["status"], row["method"], row["legs"])
        else:
            with writer():
                if args.operation == "run":
                    reconcile(store)
                else:
                    decide(store, args.id, args.operation)
    elif cmd == "slack":
        if args.operation == "preview":
            week = sunday(now().astimezone(EASTERN).date())
            print(slack.preview(week - timedelta(days=7), week - timedelta(days=1)))
        else:
            slack.recover(args.start, args.ts)
    elif cmd == "jobs":
        for job in store.db.jobs.find().sort("createdAt", -1).limit(100):
            print(job["_id"], job["job"], job.get("status", ""), job.get("next", ""))
    elif cmd == "status":
        usage, collections = check_capacity(store, slack)
        print(store.mode, len(store.accounts()), "active accounts", usage, "bytes", collections, "collections")
        for acct in store.accounts():
            print(acct["name"], acct.get("lastSuccessfulSync", "unsynced"), acct.get("coverage", []))


def main():
    os.umask(0o077)
    args = parser().parse_args()
    if args.command in ("export", "backfill") and not getattr(args, "resume", None):
        if (args.all and (args.start or args.end)) or (not args.all and not (args.start and args.end)):
            parser().error("Choose --all or provide both --start and --end")
    setup_logging()
    slack = None
    try:
        if args.command == "keys" and args.operation == "generate":
            if not args.path:
                parser().error("Supply an output path outside the checkout")
            keygen(args.path)
            return 0
        if args.command == "listener":
            enabled = os.getenv("SLACK_ENABLED", "").lower() == "true"
            return listen(directory() if enabled else None, SOCKET)
        store = Store.configured()
        if args.command == "init":
            store.initialize()
            print("Analytics initialized", store.mode)
            return 0
        store.check_mode()
        if args.command == "backend":
            store.vault.verify()
        slack = Slack(store)
        return execute(store, slack, args)
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        report_error(slack, error, "Analytics command failed")
        if type(error) is ValueError and error.__traceback__:
            trace = error.__traceback__
            while trace.tb_next:
                trace = trace.tb_next
            if trace.tb_frame.f_globals.get("__name__", "").startswith("analytics."):
                logging.error("%s", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
