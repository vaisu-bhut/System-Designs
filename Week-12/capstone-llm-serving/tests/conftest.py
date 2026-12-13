"""Fixtures: fake llama-servers in threads, the real gateway in a subprocess.

The gateway runs as its own uvicorn process (real sockets, real client
disconnects, real timeouts), configured only through environment variables,
exactly as ECS runs it.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY_DIR = os.path.join(ROOT, "services", "gateway")
sys.path.insert(0, GATEWAY_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fake_llama import FakeLlama, ServerThread  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_llama():
    """fake_llama(**FakeLlama kwargs) -> (fake, url)"""
    servers = []

    def make(**kwargs):
        fake = FakeLlama(**kwargs)
        port = free_port()
        servers.append(ServerThread(fake.app(), port).start())
        return fake, "http://127.0.0.1:{}".format(port)

    yield make
    for s in servers:
        s.stop()


class Gateway:
    def __init__(self, url: str, proc: subprocess.Popen, log_path: str):
        self.url = url
        self.proc = proc
        self.log_path = log_path

    def log(self) -> str:
        with open(self.log_path, encoding="utf-8", errors="replace") as f:
            return f.read()


@pytest.fixture
def gateway():
    """gateway(env) -> Gateway, started and healthy; checked for tracebacks at teardown."""
    started = []

    def start(env: dict, wait_pools_s: float = 0.0) -> Gateway:
        port = free_port()
        log_file = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False)
        full_env = dict(os.environ)
        full_env.update({"EMIT_METRICS": "false", "SAFETY_MODE": "off", "HEALTH_POLL_S": "0.5",
                         "METRICS_POLL_S": "2", "PYTHONUNBUFFERED": "1", "UI_DIR": "/nonexistent"})
        full_env.update({k: str(v) for k, v in env.items()})
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port),
             "--log-level", "warning"],
            cwd=GATEWAY_DIR, env=full_env, stdout=log_file, stderr=subprocess.STDOUT)
        gw = Gateway("http://127.0.0.1:{}".format(port), proc, log_file.name)
        started.append(gw)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if httpx.get(gw.url + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("gateway did not start:\n" + gw.log())
        if wait_pools_s:
            time.sleep(wait_pools_s)   # let the health poller see the pools
        return gw

    yield start
    for gw in started:
        gw.proc.terminate()
        try:
            gw.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            gw.proc.kill()
        text = gw.log()
        assert "unhandled_exception" not in text, "gateway hit an unhandled exception:\n" + text[-3000:]
        assert "Traceback" not in text, "gateway printed a traceback:\n" + text[-3000:]
