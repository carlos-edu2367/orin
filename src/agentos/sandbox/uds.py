"""Linux-safe AF_UNIX socket bind/connect helpers bypassing the 108-byte sun_path limit."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import sys

# Linux struct sockaddr_un.sun_path is 108 bytes including NUL terminator.
# Switch to /proc/self/fd/<dir_fd>/<name> well before the limit so long data_dir
# or pytest-xdist tmp_path hierarchies never fail with OSError("AF_UNIX path too long").
LINUX_UDS_MAX_PATH_BYTES = 96


@contextmanager
def unix_socket_address(
    path: Path | str,
    *,
    platform: str | None = None,
) -> Iterator[str]:
    """Yield a bind/connect address for ``path`` that stays within Linux's 108-byte sun_path limit.

    On Linux, when ``len(os.fsencode(path)) > LINUX_UDS_MAX_PATH_BYTES``, opens the parent
    directory with ``O_RDONLY | O_DIRECTORY`` and yields ``/proc/self/fd/<dir_fd>/<name>``,
    closing ``dir_fd`` when the context exits. The socket inode is created/accessed at the
    exact ``path`` without changing process cwd.
    """
    target = Path(path)
    raw = str(target)
    active_platform = sys.platform if platform is None else platform
    if active_platform.startswith("linux") and len(os.fsencode(raw)) > LINUX_UDS_MAX_PATH_BYTES:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
        dir_fd = os.open(str(target.parent), flags)
        try:
            yield f"/proc/self/fd/{dir_fd}/{target.name}"
        finally:
            os.close(dir_fd)
        return
    yield raw


def bind_unix_socket(
    path: Path | str,
    *,
    backlog: int = 32,
    mode: int | None = 0o600,
    timeout: float | None = None,
    nonblocking: bool = False,
) -> socket.socket:
    """Create, bind, chmod, and listen on an AF_UNIX stream socket safely for any path length."""
    if not hasattr(socket, "AF_UNIX"):
        raise OSError("AF_UNIX sockets are not supported on this platform")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with unix_socket_address(target) as bind_addr:
            sock.bind(bind_addr)
        if mode is not None and os.name != "nt":
            os.chmod(target, mode)
        sock.listen(backlog)
        if nonblocking:
            sock.setblocking(False)
        elif timeout is not None:
            sock.settimeout(timeout)
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def connect_unix_socket(
    path: Path | str,
    *,
    timeout: float | None = None,
) -> socket.socket:
    """Connect an AF_UNIX stream socket to ``path`` safely for any path length."""
    if not hasattr(socket, "AF_UNIX"):
        raise OSError("AF_UNIX sockets are not supported on this platform")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if timeout is not None:
            sock.settimeout(timeout)
        with unix_socket_address(path) as connect_addr:
            sock.connect(connect_addr)
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


__all__ = [
    "LINUX_UDS_MAX_PATH_BYTES",
    "bind_unix_socket",
    "connect_unix_socket",
    "unix_socket_address",
]
