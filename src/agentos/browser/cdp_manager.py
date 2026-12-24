"""Managed Chromium CDP lifecycle backed by ``LocalValidatingProxy`` (R-67)."""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .local_proxy import LocalValidatingProxy, default_orin_blocked_loopback_ports
from .secret_filler import BrowserSnapshotRegistry, CdpCommandCaller, SecretFiller, WorkerControlServer

_LOGGER = logging.getLogger(__name__)


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _playwright_chromium_candidates() -> list[Path]:
    roots: list[Path] = []
    env_pw = str(os.getenv("PLAYWRIGHT_BROWSERS_PATH", "") or "").strip()
    if env_pw and env_pw != "0":
        roots.append(Path(env_pw))
    if os.name == "nt":
        local_app = os.getenv("LOCALAPPDATA")
        if local_app:
            roots.append(Path(local_app) / "ms-playwright")
    else:
        home = Path.home()
        roots.append(home / ".cache" / "ms-playwright")
        roots.append(home / "Library" / "Caches" / "ms-playwright")

    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in ("chromium-*", "chromium_headless_shell-*"):
            for entry in sorted(root.glob(pattern), reverse=True):
                if not entry.is_dir():
                    continue
                for rel in (
                    "chrome-win/chrome.exe",
                    "chrome-win64/chrome.exe",
                    "chrome-headless-shell-win64/chrome-headless-shell.exe",
                    "chrome-linux/chrome",
                    "chrome-linux64/chrome",
                    "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
                    "chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium",
                ):
                    cand = entry / rel
                    if cand.is_file():
                        found.append(cand)
    return found


def find_chromium_executable() -> str | None:
    """Locate a local Chromium/Chrome/Edge executable usable for CDP."""
    env_bin = str(os.getenv("ORIN_CHROMIUM_PATH", "") or "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        for base in (os.getenv("PROGRAMFILES"), os.getenv("PROGRAMFILES(X86)"), os.getenv("LOCALAPPDATA")):
            if not base:
                continue
            for rel in (
                "Google/Chrome/Application/chrome.exe",
                "Microsoft/Edge/Application/msedge.exe",
                "Chromium/Application/chrome.exe",
            ):
                candidate = Path(base) / rel
                if candidate.is_file():
                    return str(candidate)
    for pw_candidate in _playwright_chromium_candidates():
        if pw_candidate.is_file():
            return str(pw_candidate)
    return None


def build_chromium_command(
    executable: str,
    *,
    cdp_port: int,
    proxy_url: str,
    user_data_dir: Path,
    headless: bool = True,
    extra_args: Iterable[str] = (),
) -> list[str]:
    """Build Chromium argv enforcing mandatory loopback proxy (including ``<-loopback>`` bypass override)."""
    args = [
        str(executable),
        f"--remote-debugging-port={int(cdp_port)}",
        "--remote-debugging-address=127.0.0.1",
        f"--proxy-server={proxy_url}",
        # Crucial R-67 flag: override Chromium's implicit loopback bypass so even
        # http://127.0.0.1:<orin_port> goes through LocalValidatingProxy and gets 403.
        "--proxy-bypass-list=<-loopback>",
        f"--user-data-dir={os.fspath(user_data_dir)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
    ]
    if headless:
        args.append("--headless=new")
    args.extend(str(a) for a in extra_args)
    return args


def _windows_job_for(process: Any) -> Any:
    if os.name != "nt" or not isinstance(getattr(process, "pid", None), int):
        return None
    try:
        from agentos.hooks.processes import _WindowsJob

        job = _WindowsJob(kill_on_close=True)
    except Exception:
        return None
    try:
        if job.assign(process.pid, root_handle=getattr(process, "_handle", None)):
            return job
    except Exception:
        pass
    job.close()
    return None


def _close_windows_job(job: Any) -> None:
    if job is None:
        return
    try:
        job.close()
    except Exception:
        pass


def cdp_manager_enabled() -> bool:
    raw = str(os.getenv("ORIN_BROWSER_CDP_MANAGER", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


class CdpBrowserManager:
    """Manages one Chromium process + ``LocalValidatingProxy`` pair per browser session/conversation."""

    def __init__(
        self,
        *,
        user_data_dir: Path | None = None,
        executable: str | None = None,
        headless: bool = True,
        worker_control_port: int | None = None,
        extra_blocked_ports: Iterable[int] = (),
        resolver: Callable[[str], tuple[str, ...]] | None = None,
        popen_factory: Callable[..., Any] | None = None,
        wait_for_cdp: bool = True,
        conversation_id: str | None = None,
        user_id: str | None = None,
        handoff_store: Any | None = None,
        snapshot_registry: BrowserSnapshotRegistry | None = None,
        cdp_caller: CdpCommandCaller | None = None,
        enable_worker_control: bool = True,
    ) -> None:
        self._explicit_user_data_dir = user_data_dir
        self._ephemeral_dir: tempfile.TemporaryDirectory[str] | None = None
        self._executable = executable
        self._headless = bool(headless)
        self._worker_control_port = worker_control_port
        self._extra_blocked_ports = tuple(int(p) for p in extra_blocked_ports if int(p) > 0)
        self._resolver = resolver
        self._popen_factory = popen_factory or subprocess.Popen
        self._wait_for_cdp = wait_for_cdp
        self._conversation_id = str(conversation_id).strip() if conversation_id else None
        self._user_id = str(user_id).strip() if user_id else "local"
        self._handoff_store = handoff_store
        self._snapshot_registry = snapshot_registry or BrowserSnapshotRegistry()
        self._cdp_caller = cdp_caller
        self._enable_worker_control = bool(enable_worker_control)

        self._proxy: LocalValidatingProxy | None = None
        self._control_server: WorkerControlServer | None = None
        self._process: Any = None
        self._job: Any = None
        self._cdp_port: int = 0
        self._command: list[str] = []
        self._closed = False

    @property
    def snapshot_registry(self) -> BrowserSnapshotRegistry:
        return self._snapshot_registry

    @property
    def worker_control_port(self) -> int:
        if self._control_server is not None and self._control_server.port > 0:
            return self._control_server.port
        return int(self._worker_control_port or 0)

    @property
    def control_token(self) -> str:
        return self._control_server.control_token if self._control_server is not None else ""

    @property
    def cdp_port(self) -> int:
        return self._cdp_port

    @property
    def cdp_endpoint(self) -> str:
        if self._cdp_port <= 0:
            raise RuntimeError("CdpBrowserManager is not started")
        return f"http://127.0.0.1:{self._cdp_port}"

    @property
    def proxy(self) -> LocalValidatingProxy | None:
        return self._proxy

    @property
    def command(self) -> tuple[str, ...]:
        return tuple(self._command)

    def start(self) -> str:
        if self._process is not None and self._cdp_port > 0:
            return self.cdp_endpoint

        executable = self._executable or find_chromium_executable()
        if not executable:
            raise RuntimeError("No Chromium/Chrome/Edge executable found for CdpBrowserManager")

        cdp_port = _pick_free_loopback_port()
        blocked = default_orin_blocked_loopback_ports(
            cdp_port=cdp_port,
            worker_control_port=self._worker_control_port,
            extra_ports=self._extra_blocked_ports,
        )
        proxy = LocalValidatingProxy(
            blocked_loopback_ports=blocked,
            resolver=self._resolver,
        )
        proxy.start()
        # Ensure both cdp_port and proxy.port are blocked
        proxy.add_blocked_loopback_ports(cdp_port, proxy.port, self._worker_control_port)

        if self._explicit_user_data_dir is not None:
            data_dir = self._explicit_user_data_dir
            data_dir.mkdir(parents=True, exist_ok=True)
        else:
            self._ephemeral_dir = tempfile.TemporaryDirectory(prefix="orin-cdp-")
            data_dir = Path(self._ephemeral_dir.name)

        cmd = build_chromium_command(
            executable,
            cdp_port=cdp_port,
            proxy_url=proxy.proxy_url,
            user_data_dir=data_dir,
            headless=self._headless,
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = self._popen_factory(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception:
            proxy.stop()
            if self._ephemeral_dir is not None:
                self._ephemeral_dir.cleanup()
                self._ephemeral_dir = None
            raise

        self._proxy = proxy
        self._process = proc
        self._job = _windows_job_for(proc)
        self._cdp_port = cdp_port
        self._command = cmd
        self._closed = False

        if self._enable_worker_control and self._conversation_id:
            filler = SecretFiller(
                registry=self._snapshot_registry,
                cdp_port=cdp_port,
                cdp_caller=self._cdp_caller,
            )
            ctrl = WorkerControlServer(
                conversation_id=self._conversation_id,
                user_id=self._user_id,
                secret_filler=filler,
                handoff_store=self._handoff_store,
            )
            ctrl_port = ctrl.start()
            self._control_server = ctrl
            proxy.add_blocked_loopback_ports(ctrl_port)
            if self._handoff_store is not None:
                try:
                    self._handoff_store.upsert_cdp_session(
                        conversation_id=self._conversation_id,
                        user_id=self._user_id,
                        cdp_port=cdp_port,
                        proxy_port=proxy.port,
                        worker_control_port=ctrl_port,
                        control_token=ctrl.control_token,
                        pid=int(getattr(proc, "pid", 0) or 0),
                        status="active",
                    )
                except Exception:
                    _LOGGER.debug("failed to register browser_cdp_sessions row", exc_info=True)

        if self._wait_for_cdp:
            self._wait_until_cdp_ready(cdp_port, timeout=10.0)

        return self.cdp_endpoint

    def _wait_until_cdp_ready(self, port: int, *, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._process is not None and callable(getattr(self._process, "poll", None)):
                if self._process.poll() is not None:
                    return
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.05)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        ctrl = self._control_server
        self._control_server = None
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception:
                pass
        if self._conversation_id:
            self._snapshot_registry.clear_conversation(self._conversation_id)
            if self._handoff_store is not None:
                try:
                    self._handoff_store.close_cdp_session(self._conversation_id)
                except Exception:
                    pass
        proc = self._process
        self._process = None
        if proc is not None:
            try:
                if callable(getattr(proc, "poll", None)) and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except Exception:
                        if callable(getattr(proc, "kill", None)):
                            proc.kill()
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("CdpBrowserManager terminate error: %s", exc)
        _close_windows_job(self._job)
        self._job = None
        proxy = self._proxy
        self._proxy = None
        if proxy is not None:
            try:
                proxy.stop()
            except Exception:
                pass
        if self._ephemeral_dir is not None:
            try:
                self._ephemeral_dir.cleanup()
            except Exception:
                pass
            self._ephemeral_dir = None
        self._cdp_port = 0


__all__ = [
    "CdpBrowserManager",
    "build_chromium_command",
    "cdp_manager_enabled",
    "find_chromium_executable",
]
