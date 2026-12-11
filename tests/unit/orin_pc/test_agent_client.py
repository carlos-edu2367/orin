"""Unit tests for persistent NDJSON AgentClient."""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import pytest

from agentos.orin_pc.agent_client import AgentClient
from agentos.orin_pc.models import OrinPcAgentError
from agentos.orin_pc.wsl import WslRunner


class _FakeAgentProcess:
    """In-memory bidirectional pipe process simulating ``orin-pc-agent serve``."""

    def __init__(self, handler) -> None:
        self._handler = handler
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self.stdin = os.fdopen(in_w, "wb", buffering=0)
        self.stdout = os.fdopen(out_r, "rb", buffering=0)
        self.stderr = None
        self._in_r = os.fdopen(in_r, "rb", buffering=0)
        self._out_w = os.fdopen(out_w, "wb", buffering=0)
        self._returncode: int | None = None
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self._stop(0)

    def kill(self) -> None:
        self._stop(9)

    def wait(self, timeout: float | None = None) -> int:
        self._closed.wait(timeout=timeout)
        return self._returncode if self._returncode is not None else 0

    def crash(self) -> None:
        self._stop(1)

    def _stop(self, code: int) -> None:
        if self._returncode is None:
            self._returncode = code
        # Close only the write ends from outside the reader threads to avoid Windows CRT pipe deadlocks.
        for stream in (self._out_w, self.stdin):
            try:
                stream.close()
            except OSError:
                pass
        self._closed.set()

    def _serve(self) -> None:
        try:
            for raw_line in self._in_r:
                if self._returncode is not None:
                    break
                req = json.loads(raw_line.decode("utf-8"))
                resp = self._handler(req, self)
                if resp is not None:
                    data = (json.dumps(resp) + "\n").encode("utf-8")
                    self._out_w.write(data)
        except OSError:
            pass
        finally:
            try:
                self._in_r.close()
            except OSError:
                pass
            self._stop(0)


class _SpawningRunner(WslRunner):
    def __init__(self, handler) -> None:
        super().__init__(executable="wsl.exe")
        self._handler = handler
        self.spawn_count = 0
        self.processes: list[_FakeAgentProcess] = []
        self.last_args: list[str] = []

    def spawn(self, args, **kwargs) -> Any:
        self.spawn_count += 1
        self.last_args = list(args)
        proc = _FakeAgentProcess(self._handler)
        self.processes.append(proc)
        return proc


def test_agent_client_typed_calls_and_errors() -> None:
    def handler(req, _proc):
        op = req["op"]
        if op == "hello":
            return {"id": req["id"], "ok": True, "result": {"protocol": 1, "agent_version": "1.0", "provision_version": 1}}
        if op == "session_start":
            w, h = req["args"]["width"], req["args"]["height"]
            return {"id": req["id"], "ok": True, "result": {"started": True, "geometry": f"{w}x{h}", "vnc_socket": "/home/orin/.orin-pc/run/vnc.sock"}}
        if op == "read_file":
            return {"id": req["id"], "ok": False, "error": {"code": "denied", "message": "Caminho negado"}}
        return {"id": req["id"], "ok": True, "result": {"echo": op}}

    runner = _SpawningRunner(handler)
    client = AgentClient(runner, distro="orin-pc-test", default_timeout=5.0)
    client.connect()
    try:
        assert runner.last_args == ["-d", "orin-pc-test", "-u", "orin", "--exec", "/usr/bin/python3", "/opt/orin-pc/bin/orin-pc-agent", "serve"]
        hello = client.hello()
        assert hello["provision_version"] == 1
        sess = client.session_start(1600, 900)
        assert sess["geometry"] == "1600x900"

        with pytest.raises(OrinPcAgentError) as exc:
            client.read_file("/home/orin/.ssh/id_rsa")
        assert exc.value.code == "denied"
        assert "negado" in exc.value.message.lower()
    finally:
        client.close()


def test_agent_client_correlates_parallel_requests_out_of_order() -> None:
    def handler(req, proc):
        def _reply():
            delay = 0.08 if req["op"] == "slow" else 0.01
            time.sleep(delay)
            resp = {"id": req["id"], "ok": True, "result": {"op": req["op"]}}
            proc._out_w.write((json.dumps(resp) + "\n").encode("utf-8"))

        threading.Thread(target=_reply, daemon=True).start()
        return None

    runner = _SpawningRunner(handler)
    client = AgentClient(runner, default_timeout=5.0)
    client.connect()
    try:
        results: dict[str, dict[str, Any]] = {}

        def run_call(op: str) -> None:
            results[op] = client.call(op, {})

        t1 = threading.Thread(target=run_call, args=("slow",))
        t2 = threading.Thread(target=run_call, args=("fast",))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert results["slow"] == {"op": "slow"}
        assert results["fast"] == {"op": "fast"}
    finally:
        client.close()


def test_agent_client_times_out_and_restarts_after_crash() -> None:
    def handler(req, _proc):
        if req["op"] == "hang":
            return None
        return {"id": req["id"], "ok": True, "result": {"ok": True}}

    runner = _SpawningRunner(handler)
    client = AgentClient(runner, default_timeout=0.15)
    client.connect()
    try:
        with pytest.raises(OrinPcAgentError) as exc:
            client.call("hang")
        assert exc.value.code == "timeout"

        # Simulate unexpected agent crash
        runner.processes[0].crash()
        time.sleep(0.05)

        # Next call automatically respawns the agent process
        res = client.health()
        assert res == {"ok": True}
        assert runner.spawn_count == 2
    finally:
        client.close()
