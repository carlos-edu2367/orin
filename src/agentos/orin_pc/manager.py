"""Lifecycle manager for the dedicated Orin PC WSL2 distro, agent, and VNC relays."""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from agentos.installation import orin_paths

from .agent_client import AgentClient
from .models import (
    DEFAULT_DISTRO,
    LINUX_USER,
    MAX_VIEWERS,
    PROVISION_VERSION,
    VNC_SOCKET,
    OrinPcAgentError,
    OrinPcError,
    OrinPcWslError,
    PcErrorInfo,
    PcInstallProgress,
    PcSessionInfo,
    PcState,
    PcStatus,
    PcUnavailableReason,
    PcWslInfo,
    parse_resolution,
    validate_password,
)
from .provisioner import Provisioner
from .settings import OrinPcSettingsStore, OrinPcStateStore
from .wsl import WslDistroInfo, WslRunner, WslVersionInfo

logger = logging.getLogger(__name__)
# Command of the detached client that keeps the distro running after Orin closes (keep_running_on_exit).
_KEEP_ALIVE_CMD = "/bin/sleep infinity"

DEFAULT_STATUS_CACHE_TTL = 2.0
_TRANSITIONAL_STATES = frozenset(
    {
        PcState.INSTALLING,
        PcState.STARTING,
        PcState.STOPPING,
        PcState.UNINSTALLING,
    }
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _install_incomplete_error() -> PcErrorInfo:
    return PcErrorInfo(
        code="install_incomplete",
        message=(
            "A instalação do Orin PC não terminou. Instale de novo para concluir; "
            "o que já foi baixado é reaproveitado."
        ),
    )


def _scrub_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[REDACTED]")
    return text


def _wsl_unavailable_status_code(reason: PcUnavailableReason) -> int:
    return 504 if reason is PcUnavailableReason.WSL_TIMEOUT else 503


@dataclass(frozen=True, slots=True)
class _WslStatusSnapshot:
    checked_at: float
    wsl_info: WslVersionInfo
    unavailable: PcUnavailableReason | None
    networking_mode: str
    distro_entry: WslDistroInfo | None
    distro_checked: bool


class VncRelayHandle:
    """Handle around one ``wsl.exe ... socat STDIO UNIX-CONNECT:vnc.sock`` relay process."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        *,
        on_close: Callable[["VncRelayHandle"], None] | None = None,
    ) -> None:
        self._process = process
        self._on_close = on_close
        self._lock = threading.Lock()
        self._closed = False

    @property
    def process(self) -> subprocess.Popen[bytes]:
        return self._process

    @property
    def stdin(self):
        return self._process.stdin

    @property
    def stdout(self):
        return self._process.stdout

    def is_alive(self) -> bool:
        return not self._closed and self._process.poll() is None

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError:
            pass
        if self._process.poll() is None:
            try:
                self._process.terminate()
                self._process.wait(timeout=2.0)
            except Exception:
                try:
                    self._process.kill()
                except OSError:
                    pass
        if self._on_close is not None:
            try:
                self._on_close(self)
            except Exception:
                logger.debug("orin_pc: relay on_close failed", exc_info=True)


class OrinPcManager:
    """Manages installation, lifecycle, settings, agent RPC, and VNC relays for Orin PC."""

    def __init__(
        self,
        *,
        distro: str = DEFAULT_DISTRO,
        data_dir: str | Path | None = None,
        disk_dir: str | Path | None = None,
        runner: WslRunner | None = None,
        provisioner: Provisioner | None = None,
        settings_store: OrinPcSettingsStore | None = None,
        state_store: OrinPcStateStore | None = None,
        agent_client_factory: Callable[[WslRunner, str], AgentClient] | None = None,
        assets_dir: str | Path | None = None,
        max_viewers: int = MAX_VIEWERS,
        owner_id: str | None = None,
        status_cache_ttl: float = DEFAULT_STATUS_CACHE_TTL,
        keep_alive_client: bool | None = None,
    ) -> None:
        self._distro = distro
        # The detached keep-alive ``wsl.exe`` only runs against the real WSL (an injected runner is a test double).
        self._keep_alive_client = bool(runner is None) if keep_alive_client is None else bool(keep_alive_client)
        base_data = Path(data_dir) if data_dir is not None else orin_paths().data / "orin-pc"
        self._data_dir = base_data
        self._disk_dir = Path(disk_dir) if disk_dir is not None else base_data / "disk"
        self._runner = runner if runner is not None else WslRunner()
        self._provisioner = (
            provisioner
            if provisioner is not None
            else Provisioner(
                self._runner,
                distro=self._distro,
                disk_dir=self._disk_dir,
                data_dir=self._data_dir,
                assets_dir=Path(assets_dir) if assets_dir is not None else None,
                owner_id=owner_id,
            )
        )
        self._settings_store = (
            settings_store if settings_store is not None else OrinPcSettingsStore(base_data / "settings.json")
        )
        self._state_store = (
            state_store if state_store is not None else OrinPcStateStore(base_data / "state.json")
        )
        self._agent_factory = agent_client_factory or (lambda r, d: AgentClient(r, d))
        self._max_viewers = max(1, int(max_viewers))
        self._status_cache_ttl = max(0.0, float(status_cache_ttl))

        # Non-reentrant operation lock serializing lifecycle mutations (M3).
        self._op_lock = threading.Lock()
        self._lock = threading.RLock()
        self._state: PcState = PcState.NOT_INSTALLED
        self._install_progress: PcInstallProgress | None = None
        self._error: PcErrorInfo | None = None
        self._provision_version: int | None = None
        self._needs_restart: bool = False
        self._session: PcSessionInfo | None = None
        self._agent: AgentClient | None = None
        self._relays: set[VncRelayHandle] = set()
        self._install_thread: threading.Thread | None = None
        self._install_cancel_event: threading.Event | None = None
        # The desktop survives an Orin restart (keep_running_on_exit): reattach to it once, without a click.
        self._reattach_attempted = False
        self._status_cache: _WslStatusSnapshot | None = None

        # Preserve a live PC's state.json when the distro really is Running in WSL (B3):
        # only rewrite state.json when the observed state actually diverges from what was persisted.
        persisted = self._state_store.load()
        if persisted is not None and isinstance(persisted.get("provision_version"), int):
            self._provision_version = persisted["provision_version"]
            self._state = PcState.STOPPED
        else:
            self._state = PcState.NOT_INSTALLED

        if persisted is not None:
            persisted_state = str(persisted.get("state") or "")
            if persisted_state == PcState.RUNNING.value:
                distro_entry: WslDistroInfo | None = None
                wsl_checked = False
                try:
                    distro_entry = self._runner.find_distro(self._distro)
                    wsl_checked = True
                except OrinPcWslError:
                    wsl_checked = False
                if wsl_checked and (distro_entry is None or distro_entry.state.lower() != "running"):
                    if distro_entry is None:
                        self._provision_version = None
                        self._state = PcState.NOT_INSTALLED
                    self._write_state_locked()
            elif persisted_state != self._state.value:
                self._write_state_locked()

    @property
    def distro(self) -> str:
        return self._distro

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def disk_dir(self) -> Path:
        return self._disk_dir

    def _invalidate_status_cache(self) -> None:
        with self._lock:
            self._status_cache = None

    def _query_wsl_status(self, *, need_distro: bool) -> _WslStatusSnapshot:
        now = time.monotonic()
        with self._lock:
            cached = self._status_cache
            if (
                cached is not None
                and self._status_cache_ttl > 0
                and (now - cached.checked_at) < self._status_cache_ttl
                and (not need_distro or cached.distro_checked or cached.unavailable is not None)
            ):
                return cached

        wsl_info, unavailable = self._provisioner.check_wsl()
        networking_mode = self._runner.networking_mode()
        distro_entry: WslDistroInfo | None = None
        distro_checked = False
        if unavailable is None and need_distro:
            distro_entry = self._runner.find_distro(self._distro)
            distro_checked = True

        snap = _WslStatusSnapshot(
            checked_at=time.monotonic(),
            wsl_info=wsl_info,
            unavailable=unavailable,
            networking_mode=networking_mode,
            distro_entry=distro_entry,
            distro_checked=distro_checked,
        )
        with self._lock:
            self._status_cache = snap
        return snap

    def status(self) -> dict[str, Any]:
        """Return the current ``PcStatus`` payload."""
        with self._lock:
            transitional = self._state in _TRANSITIONAL_STATES

        wsl_snap = self._query_wsl_status(need_distro=not transitional)
        wsl_payload = PcWslInfo(
            version=wsl_snap.wsl_info.wsl_version,
            networking_mode=wsl_snap.networking_mode,
        )
        settings = self._settings_store.load()

        if wsl_snap.unavailable is not None:
            with self._lock:
                self._prune_dead_relays_locked()
                return PcStatus(
                    available=False,
                    unavailable_reason=wsl_snap.unavailable,
                    state=self._state,
                    install=self._install_progress,
                    error=self._error,
                    provision_version=self._provision_version,
                    expected_provision_version=PROVISION_VERSION,
                    needs_reprovision=False,
                    needs_restart=self._needs_restart,
                    settings=settings,
                    session=self._session,
                    wsl=wsl_payload,
                    viewers=len(self._relays),
                ).to_dict()

        distro_entry = wsl_snap.distro_entry
        if not transitional:
            installed_version: int | None = None
            with self._lock:
                probe_install = (
                    distro_entry is not None
                    and self._state is PcState.NOT_INSTALLED
                    and self._provision_version is None
                )
            if probe_install:
                # A distro exists but this data dir never saw an install finish (interrupted install, or the
                # data dir was reset): ask the distro once instead of assuming it is usable.
                installed_version = self._provisioner.read_installed_provision_version()
            with self._lock:
                # Re-check in case a transition began while querying WSL
                if self._state not in _TRANSITIONAL_STATES:
                    if distro_entry is None:
                        if self._state is not PcState.ERROR and self._state is not PcState.NOT_INSTALLED:
                            self._session = None
                            self._provision_version = None
                            self._needs_restart = False
                            self._close_agent_locked()
                            self._set_state_locked(PcState.NOT_INSTALLED)
                    else:
                        if self._state is PcState.RUNNING:
                            agent_ok = self._agent is not None and self._agent.is_alive()
                            if not agent_ok or distro_entry.state.lower() != "running":
                                self._session = None
                                self._close_agent_locked()
                                self._set_state_locked(PcState.STOPPED)
                        elif self._state is PcState.NOT_INSTALLED:
                            if self._provision_version is None and installed_version is not None:
                                self._provision_version = installed_version
                            if self._provision_version is None:
                                self._error = _install_incomplete_error()
                                self._set_state_locked(PcState.ERROR)
                            else:
                                self._set_state_locked(PcState.STOPPED)

        if not transitional:
            self._maybe_reattach(distro_entry)

        with self._lock:
            self._prune_dead_relays_locked()
            needs_reprovision = (
                self._provision_version is not None and self._provision_version < PROVISION_VERSION
            )
            return PcStatus(
                available=True,
                unavailable_reason=None,
                state=self._state,
                install=self._install_progress,
                error=self._error,
                provision_version=self._provision_version,
                expected_provision_version=PROVISION_VERSION,
                needs_reprovision=needs_reprovision,
                needs_restart=self._needs_restart,
                settings=settings,
                session=self._session,
                wsl=wsl_payload,
                viewers=len(self._relays),
            ).to_dict()

    def _acquire_op_lock_or_raise(self) -> None:
        if self._op_lock.acquire(blocking=False):
            return
        with self._lock:
            state = self._state
        if state is PcState.INSTALLING:
            raise OrinPcError("installing", "A instalação do Orin PC está em andamento.", status_code=409)
        if state is PcState.STARTING:
            raise OrinPcError("starting", "O Orin PC está iniciando.", status_code=409)
        if state is PcState.STOPPING:
            raise OrinPcError("stopping", "O Orin PC está sendo desligado.", status_code=409)
        if state is PcState.UNINSTALLING:
            raise OrinPcError("uninstalling", "O Orin PC está sendo desinstalado.", status_code=409)
        raise OrinPcError("operation_in_progress", "Outra operação do Orin PC já está em andamento.", status_code=409)

    def _check_mirrored_networking_allowed(self) -> None:
        networking_mode = self._runner.networking_mode()
        settings = self._settings_store.load()
        if networking_mode == "mirrored" and not settings.allow_mirrored_networking:
            raise OrinPcError(
                "networking_mirrored",
                (
                    "O WSL está em modo de rede espelhada (networkingMode=mirrored), o que permite ao "
                    "Linux alcançar o loopback do Windows. Ative allow_mirrored_networking se quiser "
                    "ligar mesmo assim."
                ),
                status_code=409,
            )

    def install(self, password: str) -> dict[str, Any]:
        """Start background installation of the Orin PC distro and return ``installing`` status."""
        validate_password(password)
        self._acquire_op_lock_or_raise()
        try:
            _, unavailable = self._provisioner.check_wsl()
            if unavailable is not None:
                raise OrinPcError(
                    unavailable.value,
                    "WSL indisponível para instalar o Orin PC.",
                    status_code=_wsl_unavailable_status_code(unavailable),
                )

            with self._lock:
                if self._state is PcState.INSTALLING:
                    raise OrinPcError(
                        "already_installing",
                        "A instalação do Orin PC já está em andamento.",
                        status_code=409,
                    )
                if self._install_thread is not None and self._install_thread.is_alive():
                    raise OrinPcError(
                        "install_cancelling",
                        "O cancelamento da instalação anterior ainda está sendo finalizado. Tente novamente em instantes.",
                        status_code=409,
                    )
                if self._state is PcState.UNINSTALLING:
                    raise OrinPcError(
                        "uninstalling",
                        "O Orin PC está sendo desinstalado.",
                        status_code=409,
                    )
                if self._state in {PcState.RUNNING, PcState.STARTING, PcState.STOPPING}:
                    raise OrinPcError("already_installed", "O Orin PC já está instalado.", status_code=409)

            existing = self._runner.find_distro(self._distro)
            if existing is not None:
                # Reusing an existing distro is only allowed if it belongs to this installation (or can be adopted).
                self._provisioner.verify_ownership()

            with self._lock:
                if self._state is PcState.INSTALLING:
                    raise OrinPcError(
                        "already_installing",
                        "A instalação do Orin PC já está em andamento.",
                        status_code=409,
                    )
                if self._install_thread is not None and self._install_thread.is_alive():
                    raise OrinPcError(
                        "install_cancelling",
                        "O cancelamento da instalação anterior ainda está sendo finalizado. Tente novamente em instantes.",
                        status_code=409,
                    )
                if existing is not None and self._state is not PcState.ERROR:
                    self._set_state_locked(PcState.STOPPED)
                    raise OrinPcError("already_installed", "O Orin PC já está instalado.", status_code=409)
                self._error = None
                self._session = None
                self._needs_restart = False
                self._install_progress = PcInstallProgress(0.0, "starting", "Preparando instalação")
                cancel_event = threading.Event()
                self._install_cancel_event = cancel_event
                self._set_state_locked(PcState.INSTALLING)

                worker = threading.Thread(
                    target=self._run_install,
                    args=(password, cancel_event),
                    daemon=True,
                    name=f"orin-pc-install-{self._distro}",
                )
                self._install_thread = worker
                worker.start()

            self._invalidate_status_cache()
        finally:
            self._op_lock.release()

        return self.status()

    def cancel_install(self) -> dict[str, Any]:
        """Cancel an in-progress installation, killing the provisioning process tree."""
        with self._lock:
            if self._state is not PcState.INSTALLING:
                raise OrinPcError(
                    "not_installing",
                    "Nenhuma instalação do Orin PC está em andamento.",
                    status_code=409,
                )
            cancel_event = self._install_cancel_event
            worker = self._install_thread

        if cancel_event is not None:
            cancel_event.set()
        self._provisioner.cancel()

        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)

        with self._lock:
            if self._state is PcState.INSTALLING and self._install_cancel_event is cancel_event:
                self._install_progress = None
                self._error = PcErrorInfo(
                    code="install_cancelled",
                    message="A instalação do Orin PC foi cancelada.",
                )
                self._set_state_locked(PcState.ERROR)

        self._invalidate_status_cache()
        return self.status()

    def wait_for_install(self, timeout: float | None = None) -> None:
        """Wait for an active background install thread (primarily for tests)."""
        thread = self._install_thread
        if thread is not None:
            thread.join(timeout=timeout)

    def start(self) -> dict[str, Any]:
        """Start the Orin PC desktop session and connect the persistent agent."""
        self._acquire_op_lock_or_raise()
        try:
            self._start_op_locked(reattach=False)
            self._invalidate_status_cache()
        finally:
            self._op_lock.release()
        return self.status()

    def _start_op_locked(self, *, reattach: bool) -> None:
        """Start implementation; caller MUST hold ``self._op_lock``."""
        _, unavailable = self._provisioner.check_wsl()
        if unavailable is not None:
            raise OrinPcError(
                unavailable.value,
                "WSL indisponível para iniciar o Orin PC.",
                status_code=_wsl_unavailable_status_code(unavailable),
            )

        with self._lock:
            if self._state is PcState.INSTALLING:
                raise OrinPcError("installing", "A instalação do Orin PC ainda está em andamento.", status_code=409)
            self._raise_if_install_cancelling_locked()
            if self._state is PcState.STOPPING:
                raise OrinPcError("stopping", "O Orin PC está sendo desligado.", status_code=409)
            if self._state is PcState.STARTING:
                raise OrinPcError("starting", "O Orin PC já está iniciando.", status_code=409)
            if self._state is PcState.UNINSTALLING:
                raise OrinPcError("uninstalling", "O Orin PC está sendo desinstalado.", status_code=409)
            if self._state is PcState.RUNNING and self._agent is not None and self._agent.is_alive():
                return
            if reattach and self._state is not PcState.STOPPED:
                return

        self._check_mirrored_networking_allowed()

        distro_entry = self._runner.find_distro(self._distro)
        if distro_entry is None:
            with self._lock:
                self._session = None
                self._needs_restart = False
                self._set_state_locked(PcState.NOT_INSTALLED)
            raise OrinPcError("not_installed", "O Orin PC ainda não está instalado.", status_code=404)

        if self._provision_version is None:
            installed_version = self._provisioner.read_installed_provision_version()
            with self._lock:
                if installed_version is None:
                    self._session = None
                    self._error = _install_incomplete_error()
                    self._set_state_locked(PcState.ERROR)
                    raise OrinPcError(self._error.code, self._error.message, status_code=409)
                self._provision_version = installed_version

        # Adopt a legacy/provisioned distro without owner marker, or reject foreign/unrecognized ones (N5).
        self._provisioner.verify_ownership()

        with self._lock:
            self._error = None
            self._set_state_locked(PcState.STARTING)

        agent: AgentClient | None = None
        try:
            restored_wsl_conf = self._provisioner.ensure_wsl_conf(terminate_on_restore=not reattach)
            self._provisioner.ensure_x11_dir()

            agent = self._agent_factory(self._runner, self._distro)
            agent.connect()

            hello = agent.hello()
            raw_pv = hello.get("provision_version")
            provision_version = int(raw_pv) if isinstance(raw_pv, int) and not isinstance(raw_pv, bool) else None

            settings = self._settings_store.load()
            width, height = settings.initial_geometry()
            session_result = agent.session_start(width, height)
            geometry = str(session_result.get("geometry") or f"{width}x{height}")
            started_at = _utc_now_iso()

            with self._lock:
                self._close_agent_locked()
                self._agent = agent
                self._provision_version = provision_version
                self._needs_restart = bool(reattach and restored_wsl_conf)
                self._session = PcSessionInfo(geometry=geometry, started_at=started_at)
                self._error = None
                self._set_state_locked(PcState.RUNNING)
            self._sync_keep_alive(settings.keep_running_on_exit)
        except Exception as exc:
            if agent is not None:
                try:
                    agent.close()
                except Exception:
                    pass
            code = exc.code if isinstance(exc, OrinPcError) else "start_failed"
            message = exc.message if isinstance(exc, OrinPcError) else f"Falha ao iniciar o Orin PC: {exc}"
            status_code = exc.status_code if isinstance(exc, OrinPcError) else 500
            with self._lock:
                self._session = None
                self._error = PcErrorInfo(code=code, message=message)
                self._set_state_locked(PcState.ERROR)
            if isinstance(exc, OrinPcError):
                raise
            raise OrinPcError(code, message, status_code=status_code) from exc

    def stop(self) -> dict[str, Any]:
        """Stop XFCE/Xvnc, close viewers & agent, and terminate the WSL distro."""
        self._acquire_op_lock_or_raise()
        try:
            self._stop_op_locked()
            self._invalidate_status_cache()
        finally:
            self._op_lock.release()
        return self.status()

    def _stop_op_locked(self) -> None:
        """Stop implementation; caller MUST hold ``self._op_lock``."""
        with self._lock:
            if self._state is PcState.INSTALLING:
                raise OrinPcError(
                    "installing",
                    "Não é possível parar o Orin PC durante a instalação.",
                    status_code=409,
                )
            # Before any side effect: restart() must not terminate the distro and only then refuse (r4 6.1).
            self._raise_if_install_cancelling_locked()
            if self._state is PcState.STARTING:
                raise OrinPcError(
                    "starting",
                    "Não é possível parar o Orin PC enquanto ele está iniciando.",
                    status_code=409,
                )
            if self._state is PcState.STOPPING:
                raise OrinPcError("stopping", "O Orin PC já está sendo desligado.", status_code=409)
            if self._state is PcState.UNINSTALLING:
                raise OrinPcError("uninstalling", "O Orin PC está sendo desinstalado.", status_code=409)

        distro_entry = self._runner.find_distro(self._distro)
        if distro_entry is None:
            with self._lock:
                self._session = None
                self._needs_restart = False
                self._set_state_locked(PcState.NOT_INSTALLED)
            raise OrinPcError("not_installed", "O Orin PC não está instalado.", status_code=404)

        with self._lock:
            self._set_state_locked(PcState.STOPPING)
            agent = self._agent
            self._agent = None
            relays = list(self._relays)
            self._relays.clear()

        for relay in relays:
            relay.close()

        if agent is not None:
            try:
                if agent.is_alive():
                    agent.session_stop(timeout=10.0)
            except Exception:
                logger.debug("orin_pc: session_stop during stop() ignored", exc_info=True)
            finally:
                agent.close()

        try:
            self._runner.terminate(self._distro)
        except OrinPcWslError as exc:
            with self._lock:
                self._error = PcErrorInfo(code=exc.code, message=exc.message)
                self._set_state_locked(PcState.ERROR)
            raise

        with self._lock:
            self._session = None
            self._needs_restart = False
            self._error = None
            self._set_state_locked(PcState.STOPPED)

    def restart(self) -> dict[str, Any]:
        """Restart the Orin PC distro and desktop session."""
        self._acquire_op_lock_or_raise()
        try:
            # Check mirrored networking policy before stopping a running desktop (M7).
            self._check_mirrored_networking_allowed()
            with self._lock:
                currently_stopped = self._state is PcState.STOPPED and self._agent is None
            if not currently_stopped:
                self._stop_op_locked()
            self._start_op_locked(reattach=False)
            self._invalidate_status_cache()
        finally:
            self._op_lock.release()
        return self.status()

    def update_settings(
        self,
        *,
        resolution: str | None = None,
        context_sharing: bool | None = None,
        keep_running_on_exit: bool | None = None,
        allow_mirrored_networking: bool | None = None,
    ) -> dict[str, Any]:
        """Update settings atomically; apply fixed resolution live if running."""
        updated = self._settings_store.update(
            resolution=resolution,
            context_sharing=context_sharing,
            keep_running_on_exit=keep_running_on_exit,
            allow_mirrored_networking=allow_mirrored_networking,
        )
        if keep_running_on_exit is not None:
            with self._lock:
                running = self._state is PcState.RUNNING
            if running:
                self._sync_keep_alive(updated.keep_running_on_exit)
        if resolution is not None and updated.resolution != "fit":
            with self._lock:
                agent = self._agent if self._state is PcState.RUNNING else None
            if agent is not None and agent.is_alive():
                width, height = parse_resolution(updated.resolution)
                res = agent.set_resolution(width, height)
                geometry = str(res.get("geometry") or f"{width}x{height}")
                with self._lock:
                    started_at = self._session.started_at if self._session is not None else _utc_now_iso()
                    self._session = PcSessionInfo(geometry=geometry, started_at=started_at)
                    self._write_state_locked()
        return self.status()

    def _raise_if_install_cancelling_locked(self) -> None:
        """A cancelled install's worker may still be finishing; until it exits, nothing else may move the state."""
        if self._install_thread is not None and self._install_thread.is_alive():
            raise OrinPcError(
                "install_cancelling",
                "O cancelamento da instalação anterior ainda está sendo finalizado. Tente novamente em instantes.",
                status_code=409,
            )

    def _sync_keep_alive(self, keep: bool) -> None:
        """Hold the distro with a detached ``wsl.exe`` while ``keep_running_on_exit`` is on; release it when off.

        WSL stops an instance once no ``wsl.exe`` client holds it, and the agent's client dies with Orin, so without this
        the PC went down a few seconds after Orin closed. ``stop``/``uninstall`` terminate the distro, which ends the
        keep-alive client too. Best effort: a failure only means the PC stops when Orin closes.
        """
        if not self._keep_alive_client:
            return
        probe = ["-d", self._distro, "-u", LINUX_USER, "--exec", "/usr/bin/pgrep", "-u", LINUX_USER, "-fx", _KEEP_ALIVE_CMD]
        try:
            if keep:
                if self._runner.run(probe, timeout=10.0).returncode == 0:
                    return
                self._runner.spawn_detached(
                    ["-d", self._distro, "-u", LINUX_USER, "--exec", *_KEEP_ALIVE_CMD.split(" ")]
                )
            else:
                self._runner.run(
                    ["-d", self._distro, "-u", LINUX_USER, "--exec", "/usr/bin/pkill", "-u", LINUX_USER, "-fx", _KEEP_ALIVE_CMD],
                    timeout=10.0,
                )
        except Exception:  # noqa: BLE001
            logger.warning("orin_pc: could not %s the keep-alive client", "start" if keep else "stop", exc_info=True)

    def set_password(self, password: str) -> None:
        """Update the ``orin`` Linux user password via ``chpasswd`` stdin."""
        validate_password(password)
        with self._lock:
            if self._state is PcState.INSTALLING:
                raise OrinPcError(
                    "installing",
                    "Aguarde o término da instalação para alterar a senha.",
                    status_code=409,
                )
            if self._state is PcState.UNINSTALLING:
                raise OrinPcError("uninstalling", "O Orin PC está sendo desinstalado.", status_code=409)
        distro_entry = self._runner.find_distro(self._distro)
        if distro_entry is None:
            raise OrinPcError("not_installed", "O Orin PC não está instalado.", status_code=404)
        self._provisioner.set_password(password)

    def uninstall(self, confirm: str, *, remove_unrecognized: bool = False) -> dict[str, Any]:
        """Unregister the owned WSL distro and delete its local disk directory."""
        if confirm != self._distro:
            raise OrinPcError(
                "confirmation_mismatch",
                f"Confirmação inválida. Informe '{self._distro}' para desinstalar.",
                status_code=400,
            )

        self._acquire_op_lock_or_raise()
        try:
            with self._lock:
                if self._state is PcState.INSTALLING:
                    raise OrinPcError(
                        "installing",
                        "Não é possível desinstalar durante a instalação.",
                        status_code=409,
                    )
                self._raise_if_install_cancelling_locked()
                if self._state is PcState.STARTING:
                    raise OrinPcError(
                        "starting",
                        "Não é possível desinstalar enquanto o Orin PC está iniciando.",
                        status_code=409,
                    )
                if self._state is PcState.STOPPING:
                    raise OrinPcError(
                        "stopping",
                        "Não é possível desinstalar enquanto o Orin PC está desligando.",
                        status_code=409,
                    )
                if self._state is PcState.UNINSTALLING:
                    raise OrinPcError(
                        "uninstalling",
                        "A desinstalação do Orin PC já está em andamento.",
                        status_code=409,
                    )

            distro_entry = self._runner.find_distro(self._distro)
            if distro_entry is not None:
                # Refuse foreign distros (409 distro_not_owned); adopt provisioned distros without marker;
                # allow removing an unrecognized distro only when explicitly requested (N5).
                self._provisioner.verify_ownership(allow_unrecognized=remove_unrecognized)

            with self._lock:
                self._set_state_locked(PcState.UNINSTALLING)
                agent = self._agent
                self._agent = None
                relays = list(self._relays)
                self._relays.clear()

            for relay in relays:
                relay.close()
            if agent is not None:
                agent.close()

            if distro_entry is not None:
                try:
                    res = self._runner.unregister(self._distro)
                except OrinPcWslError as exc:
                    with self._lock:
                        self._error = PcErrorInfo(code=exc.code, message=exc.message)
                        self._set_state_locked(PcState.ERROR)
                    self._invalidate_status_cache()
                    raise
                if res.returncode != 0:
                    err = PcErrorInfo(
                        code="uninstall_failed",
                        message="Não foi possível remover a distro do Orin PC no WSL.",
                    )
                    with self._lock:
                        self._error = err
                        self._set_state_locked(PcState.ERROR)
                    self._invalidate_status_cache()
                    raise OrinPcError(err.code, err.message, status_code=500)

            if self._disk_dir.exists():
                shutil.rmtree(self._disk_dir, ignore_errors=True)

            with self._lock:
                self._provision_version = None
                self._needs_restart = False
                self._session = None
                self._error = None
                self._install_progress = None
                self._set_state_locked(PcState.NOT_INSTALLED)

            self._invalidate_status_cache()
        finally:
            self._op_lock.release()

        return self.status()

    # Read-only agent methods (delegated to persistent AgentClient)

    def is_running(self) -> bool:
        """Same contract as ``OrinPcClient.is_running`` so the API process can capture through the persistent
        agent (tens of ms) instead of one-shot ``wsl.exe`` calls (hundreds of ms)."""
        with self._lock:
            return self._state is PcState.RUNNING and self._agent is not None and self._agent.is_alive()

    def settings(self) -> Any:
        """Current ``PcSettings`` (same contract as ``OrinPcClient.settings``)."""
        return self._settings_store.load()

    def snapshot(self, *, max_chars: int = 6000) -> dict[str, Any]:
        return self._require_running_agent().snapshot(max_chars=max_chars)

    def screenshot(self, *, fmt: str = "jpeg", quality: int = 80) -> dict[str, Any]:
        return self._require_running_agent().screenshot(fmt=fmt, quality=quality)

    def read_file(
        self,
        path: str,
        *,
        offset: int = 1,
        limit: int = 400,
        max_bytes: int = 200_000,
    ) -> dict[str, Any]:
        return self._require_running_agent().read_file(path, offset=offset, limit=limit, max_bytes=max_bytes)

    def list_dir(self, path: str, *, max_entries: int = 200) -> dict[str, Any]:
        return self._require_running_agent().list_dir(path, max_entries=max_entries)

    def terminal_tail(self, *, lines: int = 80) -> dict[str, Any]:
        return self._require_running_agent().terminal_tail(lines=lines)

    def browser_page(self, *, mode: str = "summary", max_chars: int = 8000) -> dict[str, Any]:
        return self._require_running_agent().browser_page(mode=mode, max_chars=max_chars)

    def health(self) -> dict[str, Any]:
        return self._require_running_agent().health()

    # VNC relay bridge

    def open_vnc_relay(self) -> VncRelayHandle:
        """Spawn a per-viewer ``socat`` relay to the Xvnc Unix socket (max 4 viewers)."""
        with self._lock:
            self._prune_dead_relays_locked()
            if self._state in {PcState.NOT_INSTALLED, PcState.INSTALLING}:
                raise OrinPcError("not_installed", "O Orin PC não está instalado.", status_code=404)
            if self._state is not PcState.RUNNING:
                raise OrinPcError("not_running", "O Orin PC está desligado.", status_code=409)
            if len(self._relays) >= self._max_viewers:
                raise OrinPcError(
                    "too_many_viewers",
                    f"Limite máximo de {self._max_viewers} visualizadores simultâneos atingido.",
                    status_code=429,
                )
            proc = self._runner.spawn(
                [
                    "-d",
                    self._distro,
                    "-u",
                    LINUX_USER,
                    "--exec",
                    "/usr/bin/socat",
                    "STDIO",
                    f"UNIX-CONNECT:{VNC_SOCKET}",
                ],
                stderr=subprocess.DEVNULL,
            )
            handle = VncRelayHandle(proc, on_close=self._remove_relay)
            self._relays.add(handle)
            return handle

    # Application shutdown hook

    def shutdown(self) -> None:
        """Cancel any active install, close relays/agent, and terminate distro if keep_running_on_exit is False."""
        with self._lock:
            installing = self._state is PcState.INSTALLING
            cancel_event = self._install_cancel_event
            install_thread = self._install_thread
            agent = self._agent
            self._agent = None
            relays = list(self._relays)
            self._relays.clear()

        if installing:
            if cancel_event is not None:
                cancel_event.set()
            try:
                self._provisioner.cancel()
            except Exception:
                logger.debug("orin_pc: error cancelling install during shutdown", exc_info=True)
            if install_thread is not None and install_thread.is_alive():
                install_thread.join(timeout=5.0)
            with self._lock:
                if self._state is PcState.INSTALLING and self._install_cancel_event is cancel_event:
                    self._install_progress = None
                    self._error = PcErrorInfo(
                        code="install_cancelled",
                        message="A instalação do Orin PC foi cancelada.",
                    )
                    self._set_state_locked(PcState.ERROR)

        for relay in relays:
            relay.close()
        if agent is not None:
            try:
                agent.close()
            except Exception:
                logger.debug("orin_pc: error closing agent during shutdown", exc_info=True)

        settings = self._settings_store.load()
        if not settings.keep_running_on_exit:
            try:
                distro_entry = self._runner.find_distro(self._distro)
                if distro_entry is not None:
                    self._runner.terminate(self._distro)
            except Exception:
                logger.debug("orin_pc: error terminating distro during shutdown", exc_info=True)
            with self._lock:
                if self._state not in {PcState.NOT_INSTALLED, PcState.INSTALLING, PcState.ERROR}:
                    self._session = None
                    self._needs_restart = False
                    self._set_state_locked(PcState.STOPPED)
        self._invalidate_status_cache()

    # Internal helpers

    def _run_install(self, password: str, cancel_event: threading.Event) -> None:
        def _on_progress(progress: PcInstallProgress) -> None:
            with self._lock:
                if (
                    self._install_cancel_event is cancel_event
                    and self._state is PcState.INSTALLING
                    and not cancel_event.is_set()
                ):
                    self._install_progress = progress

        try:
            installed_version = self._provisioner.install(
                password,
                progress_cb=_on_progress,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            if cancel_event.is_set() or (isinstance(exc, OrinPcError) and exc.code == "install_cancelled"):
                code = "install_cancelled"
                safe_msg = "A instalação do Orin PC foi cancelada."
            else:
                code = exc.code if isinstance(exc, OrinPcError) else "install_failed"
                raw_msg = exc.message if isinstance(exc, OrinPcError) else f"Falha ao instalar o Orin PC: {exc}"
                safe_msg = _scrub_secret(raw_msg, password)
            logger.warning("orin_pc: installation failed (%s): %s", code, safe_msg)
            with self._lock:
                if self._install_cancel_event is not cancel_event:
                    return
                self._install_progress = None
                self._error = PcErrorInfo(code=code, message=safe_msg)
                self._set_state_locked(PcState.ERROR)
            self._invalidate_status_cache()
            return

        if cancel_event.is_set():
            with self._lock:
                if self._install_cancel_event is not cancel_event:
                    return
                self._install_progress = None
                self._error = PcErrorInfo(
                    code="install_cancelled",
                    message="A instalação do Orin PC foi cancelada.",
                )
                self._set_state_locked(PcState.ERROR)
            self._invalidate_status_cache()
            return

        with self._lock:
            if self._install_cancel_event is not cancel_event:
                return
            self._provision_version = installed_version
            self._needs_restart = False
            self._install_progress = None
            self._error = None
            self._set_state_locked(PcState.STOPPED)
        self._invalidate_status_cache()

    def _maybe_reattach(self, distro_entry: Any) -> None:
        """When the distro is already running (left on by a previous Orin process), reattach once in the
        background: session_start is idempotent, so this only reconnects the agent to the live desktop."""
        if distro_entry is None or str(getattr(distro_entry, "state", "")).lower() != "running":
            return
        with self._lock:
            if (
                self._reattach_attempted
                or self._state is not PcState.STOPPED
                or self._provision_version is None
                or self._agent is not None
            ):
                return
            self._reattach_attempted = True

        def _reattach() -> None:
            if not self._op_lock.acquire(blocking=False):
                return
            try:
                self._start_op_locked(reattach=True)
                self._invalidate_status_cache()
            except Exception:  # noqa: BLE001 - _start_op_locked already records errors when appropriate
                logger.info("orin_pc: could not reattach to the running desktop", exc_info=True)
            finally:
                self._op_lock.release()

        threading.Thread(target=_reattach, daemon=True, name=f"orin-pc-reattach-{self._distro}").start()

    def _require_running_agent(self) -> AgentClient:
        with self._lock:
            if self._state in {PcState.NOT_INSTALLED, PcState.INSTALLING}:
                raise OrinPcError("not_installed", "O Orin PC não está instalado.", status_code=404)
            if self._state is not PcState.RUNNING or self._agent is None:
                raise OrinPcError("not_running", "O Orin PC precisa estar ligado para esta operação.", status_code=409)
            return self._agent

    def _remove_relay(self, handle: VncRelayHandle) -> None:
        with self._lock:
            self._relays.discard(handle)

    def _prune_dead_relays_locked(self) -> None:
        dead = [relay for relay in self._relays if not relay.is_alive()]
        for relay in dead:
            self._relays.discard(relay)

    def _close_agent_locked(self) -> None:
        agent = self._agent
        self._agent = None
        if agent is not None:
            try:
                agent.close()
            except Exception:
                pass

    def _set_state_locked(self, new_state: PcState) -> None:
        self._state = new_state
        self._write_state_locked()

    def _write_state_locked(self) -> None:
        geometry = self._session.geometry if self._session is not None and self._state is PcState.RUNNING else None
        try:
            self._state_store.write(
                state=self._state.value,
                geometry=geometry,
                provision_version=self._provision_version,
            )
        except OSError:
            logger.debug("orin_pc: failed to persist state.json", exc_info=True)


__all__ = [
    "DEFAULT_STATUS_CACHE_TTL",
    "OrinPcAgentError",
    "OrinPcError",
    "OrinPcManager",
    "VncRelayHandle",
]
