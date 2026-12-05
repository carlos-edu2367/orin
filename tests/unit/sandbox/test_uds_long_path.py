"""Unit tests for Linux-safe AF_UNIX socket bind/connect helpers (sun_path > 108 bytes)."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import sys

import pytest

from agentos.sandbox.uds import (
    LINUX_UDS_MAX_PATH_BYTES,
    bind_unix_socket,
    connect_unix_socket,
    unix_socket_address,
)


def test_unix_socket_address_uses_proc_self_fd_for_long_linux_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deep_dir = tmp_path / ("segment_" + "a" * 30) / ("segment_" + "b" * 30) / ("segment_" + "c" * 30)
    deep_dir.mkdir(parents=True, exist_ok=True)
    sock_path = deep_dir / "mcp-claude-123456.sock"
    assert len(os.fsencode(str(sock_path))) > LINUX_UDS_MAX_PATH_BYTES

    opened: list[tuple[str, int]] = []
    closed: list[int] = []

    def fake_open(path: str, flags: int) -> int:
        opened.append((path, flags))
        return 42

    def fake_close(fd: int) -> None:
        closed.append(fd)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "close", fake_close)

    with unix_socket_address(sock_path, platform="linux") as addr:
        assert addr == "/proc/self/fd/42/mcp-claude-123456.sock"
        assert len(os.fsencode(addr)) < LINUX_UDS_MAX_PATH_BYTES
        assert opened == [(str(deep_dir), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))]
        assert closed == []

    assert closed == [42]


def test_unix_socket_address_closes_dir_fd_on_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deep_dir = tmp_path / ("x" * 60) / ("y" * 60)
    deep_dir.mkdir(parents=True, exist_ok=True)
    sock_path = deep_dir / "egress.sock"

    closed: list[int] = []
    monkeypatch.setattr(os, "open", lambda _p, _f: 77)
    monkeypatch.setattr(os, "close", lambda fd: closed.append(fd))

    with pytest.raises(RuntimeError, match="boom"):
        with unix_socket_address(sock_path, platform="linux") as addr:
            assert addr == "/proc/self/fd/77/egress.sock"
            raise RuntimeError("boom")

    assert closed == [77]


def test_unix_socket_address_keeps_short_path_and_non_linux_direct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_open(*_args, **_kwargs):
        raise AssertionError("os.open should not be called for short paths or non-Linux")

    monkeypatch.setattr(os, "open", _fail_open)

    short_path = Path("/run/orin/mcp.sock")
    with unix_socket_address(short_path, platform="linux") as addr:
        assert addr == str(short_path)

    long_path = tmp_path / ("z" * 120) / "mcp.sock"
    with unix_socket_address(long_path, platform="win32") as addr:
        assert addr == str(long_path)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="real /proc/self/fd AF_UNIX roundtrip requires Linux")
def test_real_linux_bind_and_connect_with_path_exceeding_108_bytes(tmp_path: Path) -> None:
    deep_dir = tmp_path / ("pytest_long_" + "a" * 40) / ("nested_" + "b" * 40) / ("run_" + "c" * 30)
    sock_path = deep_dir / "mcp-long-roundtrip.sock"
    assert len(os.fsencode(str(sock_path))) > 120

    server = bind_unix_socket(sock_path, backlog=4, mode=0o600, timeout=2.0)
    try:
        assert sock_path.exists()
        assert (sock_path.stat().st_mode & 0o777) == 0o600
        client = connect_unix_socket(sock_path, timeout=2.0)
        try:
            conn, _ = server.accept()
            try:
                client.sendall(b"ping")
                assert conn.recv(16) == b"ping"
            finally:
                conn.close()
        finally:
            client.close()
    finally:
        server.close()
        sock_path.unlink(missing_ok=True)


def test_bind_and_connect_unix_socket_wire_through_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deep_dir = tmp_path / ("d" * 60) / ("e" * 60)
    sock_path = deep_dir / "mcp-wired.sock"

    bound_addrs: list[str] = []
    connected_addrs: list[str] = []

    class _FakeSock:
        def bind(self, addr: str) -> None:
            bound_addrs.append(addr)

        def listen(self, _backlog: int) -> None:
            return None

        def settimeout(self, _timeout: float | None) -> None:
            return None

        def setblocking(self, _flag: bool) -> None:
            return None

        def connect(self, addr: str) -> None:
            connected_addrs.append(addr)

        def close(self) -> None:
            return None

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(socket, "socket", lambda *_a, **_kw: _FakeSock())
    monkeypatch.setattr(os, "open", lambda _p, _f: 99)
    monkeypatch.setattr(os, "close", lambda _fd: None)
    monkeypatch.setattr(os, "chmod", lambda _p, _m: None)

    server = bind_unix_socket(sock_path, backlog=16, mode=0o600, nonblocking=True)
    assert bound_addrs == ["/proc/self/fd/99/mcp-wired.sock"]
    server.close()

    client = connect_unix_socket(sock_path, timeout=1.0)
    assert connected_addrs == ["/proc/self/fd/99/mcp-wired.sock"]
    client.close()
