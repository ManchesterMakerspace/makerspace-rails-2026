import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import mongomock
import yaml

from analytics import scheduler

ROOT = Path(__file__).resolve().parents[1]


def test_container_privilege_boundary():
    spec = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services = spec["services"]
    assert set(services) == {"backend", "slack-listener"}
    listener, backend = services["slack-listener"], services["backend"]
    assert listener["secrets"] == ["directory_uri", "slack_app"]
    assert listener["volumes"] == ["ipc:/run/analytics:ro"]
    assert listener["environment"]["ANALYTICS_READONLY_URI_FILE"] == "/run/secrets/directory_uri"
    assert "ANALYTICS_MONGODB_URI_FILE" not in listener["environment"]
    assert "MEMBERSHIP_MONGODB_URI_FILE" not in listener["environment"]
    assert set(backend["secrets"]) == {"master_key", "membership_uri", "analytics_uri", "slack_bot"}
    for service in services.values():
        assert service["read_only"] and "ports" not in service and "env_file" not in service
    manifest = json.loads((ROOT / "slack-manifest.json").read_text())
    assert manifest["features"]["slash_commands"][0]["command"] == "/analytics"
    assert manifest["settings"]["socket_mode_enabled"]


def test_scheduler_partial_outage_and_restart(monkeypatch):
    clock = datetime(2026, 11, 1, 11, tzinfo=UTC)  # Sunday, November 1 at 6 AM Eastern
    store = SimpleNamespace(db=mongomock.MongoClient(tz_aware=True).analytics)
    slack = Mock(enabled=True)
    ops = {}
    for operation in ("capture", "check_capacity", "render", "sync"):
        ops[operation] = Mock()
        monkeypatch.setattr(scheduler, operation, ops[operation])
    monkeypatch.setattr(scheduler, "now", lambda: clock)
    ops["sync"].side_effect = [1, 0, 0]
    scheduler.tick(store, slack, clock)
    scheduler.tick(store, slack, clock + timedelta(minutes=5))
    assert ops["sync"].call_count == 1
    assert ops["render"].call_count == 2
    slack.weekly.assert_called_once_with(date(2026, 10, 25), date(2026, 10, 31))
    scheduler.tick(store, slack, clock + timedelta(minutes=20))
    ops["sync"].assert_called_with(store, slack, failed_only=True)
    assert ops["capture"].call_count == 1
    # Recover the previous month's missed report after downtime.
    scheduler.tick(store, slack, datetime(2026, 12, 2, 13, tzinfo=UTC))
    assert any(call.args[1:3] == (date(2026, 11, 1), date(2026, 11, 30))
               for call in ops["render"].call_args_list)
    assert slack.weekly.call_count == 2  # skip obsolete Slack messages


def test_channel_failure_retries_only_delivery(monkeypatch):
    clock = datetime(2026, 12, 6, 11, tzinfo=UTC)
    store = SimpleNamespace(db=mongomock.MongoClient(tz_aware=True).analytics)
    slack = Mock(enabled=True)
    slack.weekly.side_effect = [RuntimeError("unavailable"), None]
    monkeypatch.setattr(scheduler, "now", lambda: clock)
    for operation in ("capture", "check_capacity", "render", "sync"):
        monkeypatch.setattr(scheduler, operation, Mock(return_value=0))
    scheduler.tick(store, slack, clock)
    scheduler.tick(store, slack, clock + timedelta(minutes=20))
    assert slack.weekly.call_count == 2
    assert scheduler.render.call_count == 1
    scheduler.tick(store, slack, clock + timedelta(hours=16))
    slack.nightly.assert_called_once_with(date(2026, 12, 6), date(2026, 12, 6))
