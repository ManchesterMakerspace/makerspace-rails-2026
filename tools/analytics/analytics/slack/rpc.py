"""One bounded JSON request per connection on the private Compose socket volume."""
from __future__ import annotations

import json
import logging
import os
import socket
import socketserver
import threading
from pathlib import Path

LOG = logging.getLogger(__name__)
MAX_REQUEST = 16_384


def _packet(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _receive(stream, limit):
    data = stream.readline(limit + 1)
    if len(data) > limit or not data.endswith(b"\n"):
        raise ValueError("Invalid message length")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Expected an object")
    return value


def request(path, data, *, timeout=2):
    """The only client operation. No credentials, paths or database queries on this wire."""
    packet = _packet(data)
    if len(packet) > MAX_REQUEST:
        raise ValueError("Request too large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(os.fspath(path))
        conn.sendall(packet)
        with conn.makefile("rb") as stream:
            return _receive(stream, MAX_REQUEST)


def serve(path, dispatch, expire=None):
    """Start a local writer endpoint. The Compose volume is dedicated to this socket."""
    class Handler(socketserver.StreamRequestHandler):
        timeout = 2

        def handle(self):
            try:
                result = dispatch(_receive(self.rfile, MAX_REQUEST))
            except PermissionError:
                result = {"ok": False, "error": "access_denied"}
            except (TypeError, ValueError, KeyError):
                result = {"ok": False, "error": "invalid_request"}
            except Exception as exc:
                LOG.error("Analytics request failed (%s)", type(exc).__name__)
                result = {"ok": False, "error": "service_unavailable"}
            try:
                self.wfile.write(_packet(result))
            except OSError:
                LOG.warning("Analytics listener disconnected before acknowledgement")

    path = Path(path)
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    if path.is_socket():
        # Only remove a stale socket left by a previous backend.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(os.fspath(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise RuntimeError("Analytics backend already running")
    server = socketserver.ThreadingUnixStreamServer(os.fspath(path), Handler)
    if expire is not None:
        server.service_actions = expire
    path.chmod(0o660)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="analytics-rpc")
    thread.start()
    return server
