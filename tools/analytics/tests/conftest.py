import os
import socket
import subprocess

import pytest
from pymongo import MongoClient
from pymongo.errors import AutoReconnect


@pytest.fixture(scope="module")
def mongo_client(tmp_path_factory):
    """Always create a disposable server, never accept a user's database URI."""
    binary = os.environ.get("ANALYTICS_TEST_MONGOD")
    if not binary:
        pytest.skip("Set ANALYTICS_TEST_MONGOD to run real MongoDB tests")
    root = tmp_path_factory.mktemp("analytics-mongod")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([binary, "--bind_ip", "127.0.0.1", "--port", str(port),
                                "--dbpath", str(root), "--logpath", str(root / "mongo.log"),
                                "--wiredTigerCacheSizeGB", "0.25"],
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    client = MongoClient("127.0.0.1", port, serverSelectionTimeoutMS=12000, tz_aware=True)
    try:
        client.admin.command("ping")
        assert client.admin.command("serverStatus")["pid"] == process.pid
        yield client
    finally:
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=8)
            except (AutoReconnect, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
        client.close()
