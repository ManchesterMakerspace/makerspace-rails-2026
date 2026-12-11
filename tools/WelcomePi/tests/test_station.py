import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from welcomepi.station import StationConnection, Snapshot, EMPTY


class StationCache(unittest.TestCase):
    def test_authoritative_empty_scope_survives_restart_and_credentials_are_isolated(self):
        with tempfile.TemporaryDirectory() as folder:
            conn = StationConnection("station-a", folder)
            self.assertIsNone(conn.metadata)
            conn.install(Snapshot("a", 1, {"shops": ["s"], "tools": {}}, []))
            restored = StationConnection("station-a", folder)
            self.assertFalse(restored.online)
            self.assertEqual(restored.metadata["scope"]["shops"], ["s"])
            self.assertIsNone(StationConnection("station-b", folder).metadata)
            self.assertIsNone(StationConnection("station-a", folder, rails_uri="https://portal.example").metadata)
            with patch("welcomepi.station.request", side_effect=HTTPError("url", 401, "", {}, None)):
                restored.install(restored.fetch(8))
            self.assertEqual(StationConnection("station-a", folder).metadata["scope"], EMPTY)
            self.assertNotIn("station-a", next(Path(folder).iterdir()).read_text())
