"""Zero-config Cloudflare Quick Tunnel (`cloudflared`) binary installer and supervisor."""
from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import RemoteAccessError

_log = logging.getLogger("orin.remote_access.cloudflared")

CLOUDFLARED_RELEASES_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download"
TRYCLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
TUNNEL_REGISTERED_RE = re.compile(r"registered tunnel connection", re.IGNORECASE)
DOWNLOAD_CHUNK_BYTES = 256 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 30.0
TUNNEL_START_TIMEOUT_SECONDS = 30.0
TUNNEL_REGISTER_GRACE_SECONDS = 8.0
TUNNEL_HEALTH_PROBE_TIMEOUT_SECONDS = 15.0
TUNNEL_HEALTH_PROBE_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class CloudflaredDownloadSpec:
    asset_name: str
    download_url: str
    is_tgz: bool
    binary_name: str


def cloudflared_download_spec(
    *,
    system: str | None = None,
    machine: str | None = None,
) -> CloudflaredDownloadSpec:
    sys_name = (system or platform.system()).strip().lower()
    arch = (machine or platform.machine()).strip().lower()
    is_arm64 = arch in {"arm64", "aarch64"}

    if sys_name.startswith("win"):
        asset = "cloudflared-windows-amd64.exe"
        return CloudflaredDownloadSpec(
            asset_name=asset,
            download_url=f"{CLOUDFLARED_RELEASES_BASE}/{asset}",
            is_tgz=False,
            binary_name="cloudflared.exe",
        )
    if sys_name == "darwin":
        asset = "cloudflared-darwin-arm64.tgz" if is_arm64 else "cloudflared-darwin-amd64.tgz"
        return CloudflaredDownloadSpec(
            asset_name=asset,
            download_url=f"{CLOUDFLARED_RELEASES_BASE}/{asset}",
            is_tgz=True,
            binary_name="cloudflared",
        )
    if sys_name == "linux":
        asset = "cloudflared-linux-arm64" if is_arm64 else "cloudflared-linux-amd64"
        return CloudflaredDownloadSpec(
            asset_name=asset,
            download_url=f"{CLOUDFLARED_RELEASES_BASE}/{asset}",
            is_tgz=False,
            binary_name="cloudflared",
        )
    raise RemoteAccessError(
        f"Sistema operacional não suportado para download automático do cloudflared ({sys_name}/{arch}).",
        code="cloudflared_unsupported_platform",
    )


def find_cloudflared(bin_dir: Path) -> Path | None:
    spec = cloudflared_download_spec()
    managed = bin_dir / spec.binary_name
    if managed.is_file():
        return managed
    discovered = shutil.which("cloudflared")
    return Path(discovered) if discovered else None


def _extract_cloudflared_from_tgz(archive_path: Path, destination: Path) -> None:
    with tarfile.open(archive_path, "r:gz") as tar:
        member = next(
            (m for m in tar.getmembers() if m.isfile() and Path(m.name).name == "cloudflared"),
            None,
        )
        if member is None:
            raise RemoteAccessError(
                "O pacote baixado do cloudflared não contém o binário esperado.",
                code="cloudflared_extract_failed",
            )
        extracted = tar.extractfile(member)
        if extracted is None:
            raise RemoteAccessError(
                "Não foi possível extrair o binário do cloudflared.",
                code="cloudflared_extract_failed",
            )
        with extracted, destination.open("wb") as out:
            shutil.copyfileobj(extracted, out, length=DOWNLOAD_CHUNK_BYTES)


def ensure_cloudflared(
    bin_dir: Path,
    *,
    on_progress: Callable[[float | None], None] | None = None,
    opener: Callable[..., Any] = urlopen,
) -> Path:
    existing = find_cloudflared(bin_dir)
    if existing is not None:
        return existing

    spec = cloudflared_download_spec()
    bin_dir.mkdir(parents=True, exist_ok=True)
    target = bin_dir / spec.binary_name

    request = Request(
        spec.download_url,
        headers={"User-Agent": "Orin-Desktop/1.0 (+https://github.com/carlos-edu2367/orin)"},
    )
    fd, tmp_name = tempfile.mkstemp(prefix="cloudflared-", suffix=".tmp", dir=str(bin_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    staged_binary = bin_dir / f"{spec.binary_name}.staged"
    try:
        if on_progress:
            on_progress(0.0)
        try:
            response = opener(request, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        except (HTTPError, URLError, OSError, TimeoutError) as exc:
            raise RemoteAccessError(
                f"Não foi possível baixar o Cloudflare Tunnel automaticamente ({exc}). Verifique sua conexão com a internet.",
                code="cloudflared_download_failed",
            ) from None

        with response:
            raw_len = response.headers.get("Content-Length") if getattr(response, "headers", None) else None
            total_bytes = int(raw_len) if raw_len and str(raw_len).isdigit() else None
            downloaded = 0
            with tmp_path.open("wb") as handle:
                while True:
                    chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if on_progress and total_bytes and total_bytes > 0:
                        on_progress(min(1.0, downloaded / total_bytes))

        if downloaded < 1024:
            raise RemoteAccessError(
                "O download do Cloudflare Tunnel veio incompleto. Tente novamente.",
                code="cloudflared_download_incomplete",
            )

        if spec.is_tgz:
            _extract_cloudflared_from_tgz(tmp_path, staged_binary)
            final_source = staged_binary
        else:
            final_source = tmp_path

        if os.name != "nt":
            current_mode = final_source.stat().st_mode
            final_source.chmod(current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        os.replace(final_source, target)
        if on_progress:
            on_progress(1.0)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)
        staged_binary.unlink(missing_ok=True)


class CloudflaredTunnelProcess:
    """Supervises a single ``cloudflared tunnel --url`` child process without shell=True."""

    def __init__(
        self,
        binary: Path,
        target_url: str,
        *,
        on_exit: Callable[[int | None, str | None], None] | None = None,
        popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
    ) -> None:
        self._binary = binary
        self._target_url = target_url
        self._on_exit = on_exit
        self._popen = popen
        self._process: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._registered = threading.Event()
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._public_url: str | None = None
        self._recent_lines: deque[str] = deque(maxlen=20)

    @property
    def public_url(self) -> str | None:
        with self._lock:
            return self._public_url

    @property
    def is_alive(self) -> bool:
        proc = self._process
        return proc is not None and proc.poll() is None

    def start(self, *, timeout: float = TUNNEL_START_TIMEOUT_SECONDS) -> str:
        started_at = time.monotonic()
        cmd = [
            str(self._binary),
            "tunnel",
            "--no-autoupdate",
            "--url",
            self._target_url,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self._process = self._popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise RemoteAccessError(
                f"Não foi possível iniciar o Cloudflare Tunnel ({exc}).",
                code="cloudflared_start_failed",
            ) from None

        self._reader_thread = threading.Thread(
            target=self._pump_output,
            name="orin-cloudflared-reader",
            daemon=True,
        )
        self._reader_thread.start()

        if not self._ready.wait(timeout=timeout):
            tail = self._tail_summary()
            self.stop()
            raise RemoteAccessError(
                f"O Cloudflare Tunnel demorou demais para responder.{f' ({tail})' if tail else ''}",
                code="cloudflared_timeout",
            )

        url = self.public_url
        if not url:
            tail = self._tail_summary()
            self.stop()
            raise RemoteAccessError(
                f"O Cloudflare Tunnel encerrou antes de publicar a URL.{f' ({tail})' if tail else ''}",
                code="cloudflared_exited_early",
            )

        # Wait briefly for cloudflared to register at least one edge connection so the
        # tunnel is actually routable before the Desktop exposes the URL/QR code.
        elapsed = time.monotonic() - started_at
        remaining = max(0.0, timeout - elapsed)
        register_wait = min(remaining, TUNNEL_REGISTER_GRACE_SECONDS)
        if register_wait > 0.0 and not self._registered.is_set():
            self._registered.wait(timeout=register_wait)

        if not self.is_alive and not self._stopping.is_set():
            tail = self._tail_summary()
            self.stop()
            raise RemoteAccessError(
                f"O Cloudflare Tunnel encerrou antes de conectar à borda.{f' ({tail})' if tail else ''}",
                code="cloudflared_exited_early",
            )
        return url

    def _pump_output(self) -> None:
        proc = self._process
        assert proc is not None
        stream = proc.stdout
        if stream is not None:
            try:
                for raw_line in stream:
                    line = raw_line.strip()
                    if not line:
                        continue
                    with self._lock:
                        self._recent_lines.append(line)
                    match = TRYCLOUDFLARE_URL_RE.search(line)
                    if match and self.public_url is None:
                        with self._lock:
                            self._public_url = match.group(0)
                        self._ready.set()
                    if TUNNEL_REGISTERED_RE.search(line):
                        self._registered.set()
            except Exception:
                _log.debug("cloudflared stdout reader ended", exc_info=True)
            finally:
                try:
                    stream.close()
                except OSError:
                    pass
        code = proc.wait()
        self._ready.set()
        self._registered.set()
        if not self._stopping.is_set() and self._on_exit is not None:
            self._on_exit(code, self._tail_summary())

    def _tail_summary(self) -> str | None:
        with self._lock:
            if not self._recent_lines:
                return None
            return " | ".join(list(self._recent_lines)[-2:])[:240]

    def stop(self) -> None:
        self._stopping.set()
        proc = self._process
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
        except OSError:
            pass
        finally:
            self._process = None


def probe_tunnel_health(
    public_url: str,
    *,
    timeout: float = TUNNEL_HEALTH_PROBE_TIMEOUT_SECONDS,
    interval: float = TUNNEL_HEALTH_PROBE_INTERVAL_SECONDS,
    is_alive: Callable[[], bool] | None = None,
    should_abort: Callable[[], bool] | None = None,
    opener: Callable[..., Any] = urlopen,
) -> bool:
    """Poll ``<public_url>/healthz`` until the Cloudflare Quick Tunnel DNS & edge route respond 200.

    Returns ``True`` once reachable, or ``False`` if aborted / timed out (best-effort so
    restrictive local proxies never permanently block an otherwise live tunnel).
    """
    health_url = f"{public_url.rstrip('/')}/healthz"
    deadline = time.monotonic() + max(0.5, float(timeout))
    sleep_step = max(0.1, float(interval))

    while time.monotonic() < deadline:
        if should_abort is not None and should_abort():
            return False
        if is_alive is not None and not is_alive():
            return False

        remaining = max(0.5, deadline - time.monotonic())
        req = Request(
            health_url,
            headers={
                "Accept": "application/json",
                "User-Agent": "Orin-Desktop/1.1 (+https://github.com/carlos-edu2367/orin)",
            },
        )
        try:
            with opener(req, timeout=min(4.0, remaining)) as resp:
                status = getattr(resp, "status", None)
                if status is None and hasattr(resp, "getcode"):
                    status = resp.getcode()
                if status is not None and 200 <= int(status) < 300:
                    return True
        except (HTTPError, URLError, OSError, TimeoutError):
            pass

        if should_abort is not None and should_abort():
            return False
        if is_alive is not None and not is_alive():
            return False
        pause = min(sleep_step, max(0.0, deadline - time.monotonic()))
        if pause > 0:
            time.sleep(pause)

    return False


__all__ = [
    "CLOUDFLARED_RELEASES_BASE",
    "CloudflaredDownloadSpec",
    "CloudflaredTunnelProcess",
    "TRYCLOUDFLARE_URL_RE",
    "TUNNEL_REGISTERED_RE",
    "cloudflared_download_spec",
    "ensure_cloudflared",
    "find_cloudflared",
    "probe_tunnel_health",
]
