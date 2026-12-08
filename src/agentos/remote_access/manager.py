"""Desktop Remote Access coordinator (Cloudflare Quick Tunnel, LAN/Wi-Fi, Custom HTTPS URL)."""
from __future__ import annotations

import atexit
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from agentos.accounts.errors import AccountError
from agentos.accounts.passwords import validate_password
from agentos.accounts.services import AccountServices
from agentos.accounts.store import FIRST_USER_ID, normalize_username
from agentos.installation import orin_paths

from .cloudflared import (
    CloudflaredTunnelProcess,
    ensure_cloudflared,
    find_cloudflared,
    probe_tunnel_health,
)
from .config import (
    DEFAULT_LAN_PORT,
    RemoteAccessConfig,
    RemoteAccessConfigStore,
    RemoteAccessError,
    RemoteAccessMode,
    detect_lan_ipv4,
    validate_custom_url,
    validate_mode,
    validate_port,
)
from .listener import RemoteAccessServer

_log = logging.getLogger("orin.remote_access")


class RemoteAccessManager:
    """Manages on-demand authenticated remote access for a Desktop (local) installation."""

    def __init__(
        self,
        *,
        accounts: AccountServices,
        config_store: RemoteAccessConfigStore | None = None,
        bin_dir: Path | None = None,
        server_factory: Callable[..., RemoteAccessServer] = RemoteAccessServer,
        ensure_binary: Callable[..., Path] = ensure_cloudflared,
        find_binary: Callable[[Path], Path | None] = find_cloudflared,
        tunnel_factory: Callable[..., CloudflaredTunnelProcess] = CloudflaredTunnelProcess,
        lan_ip_detector: Callable[[], str | None] = detect_lan_ipv4,
        reachability_probe: Callable[..., bool] | None = None,
    ) -> None:
        self._accounts = accounts
        self._config_store = config_store or RemoteAccessConfigStore()
        self._bin_dir = bin_dir or (orin_paths().data / "bin")
        self._server_factory = server_factory
        self._ensure_binary = ensure_binary
        self._find_binary = find_binary
        self._tunnel_factory = tunnel_factory
        self._lan_ip_detector = lan_ip_detector
        # Only run live DNS/HTTPS readiness probes by default when using real cloudflared.
        self._reachability_probe = (
            reachability_probe
            if reachability_probe is not None
            else (probe_tunnel_health if tunnel_factory is CloudflaredTunnelProcess else None)
        )

        self._app: Any = None
        self._lock = threading.RLock()
        self._state: str = "stopped"  # stopped | downloading | starting | running | error
        self._public_url: str | None = None
        self._local_bind_url: str | None = None
        self._download_progress: float | None = None
        self._error: str | None = None
        self._started_at: str | None = None
        self._server: RemoteAccessServer | None = None
        self._tunnel: CloudflaredTunnelProcess | None = None
        self._worker_thread: threading.Thread | None = None
        self._generation: int = 0

        atexit.register(self.shutdown)

    def bind_app(self, app: Any) -> None:
        with self._lock:
            self._app = app

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._state == "running" and self._public_url is not None

    def active_public_origin(self) -> str | None:
        with self._lock:
            if self._state != "running" or not self._public_url:
                return None
            return self._public_url

    def is_password_configured(self) -> bool:
        user = self._accounts.users.get(FIRST_USER_ID)
        return user is not None and user.active and not user.must_change_password

    def configure_password(
        self,
        password: str,
        *,
        username: str | None = None,
    ) -> dict[str, object]:
        try:
            validate_password(password)
        except AccountError as exc:
            raise RemoteAccessError(str(exc), code="weak_password") from None

        config = self._config_store.load()
        target_username = config.username
        if username is not None and username.strip():
            try:
                target_username = normalize_username(username)
            except AccountError as exc:
                raise RemoteAccessError(str(exc), code="invalid_username") from None

        existing = self._accounts.users.get(FIRST_USER_ID)
        if existing is None:
            # Ensure local-user exists with the remote password hash (never plaintext).
            self._accounts.users.create(
                username=target_username,
                password=password,
                role="admin",
                must_change_password=False,
                display_name=target_username,
            )
            created_user = self._accounts.users.get(FIRST_USER_ID)
            if created_user is not None:
                target_username = created_user.username
        else:
            self._accounts.users.set_password(FIRST_USER_ID, password, temporary=False)
            target_username = existing.username

        updated_cfg = RemoteAccessConfig(
            mode=config.mode,
            lan_port=config.lan_port,
            custom_url=config.custom_url,
            username=target_username,
            auto_start=config.auto_start,
        )
        self._config_store.save(updated_cfg)
        return self.status()

    def status(self) -> dict[str, object]:
        cfg = self._config_store.load()
        user = self._accounts.users.get(FIRST_USER_ID)
        password_configured = user is not None and user.active and not user.must_change_password
        effective_username = user.username if user is not None else cfg.username
        lan_ip = self._lan_ip_detector()
        cloudflared_path = self._find_binary(self._bin_dir)

        with self._lock:
            return {
                "supported": True,
                "state": self._state,
                "running": self._state == "running",
                "mode": cfg.mode,
                "public_url": self._public_url,
                "local_bind_url": self._local_bind_url,
                "lan_ip": lan_ip,
                "lan_port": cfg.lan_port,
                "custom_url": cfg.custom_url,
                "username": effective_username,
                "password_configured": password_configured,
                "cloudflared_installed": cloudflared_path is not None,
                "download_progress": self._download_progress,
                "error": self._error,
                "started_at": self._started_at,
            }

    def start(
        self,
        *,
        mode: RemoteAccessMode | None = None,
        custom_url: str | None = None,
        lan_port: int | None = None,
        password: str | None = None,
        username: str | None = None,
    ) -> dict[str, object]:
        if password is not None and password != "":
            self.configure_password(password, username=username)

        if not self.is_password_configured():
            raise RemoteAccessError(
                "Defina uma senha de acesso remoto antes de ativar o túnel.",
                code="remote_password_required",
            )

        current_cfg = self._config_store.load()
        resolved_mode = validate_mode(mode if mode is not None else current_cfg.mode)
        resolved_port = validate_port(lan_port if lan_port is not None else current_cfg.lan_port)
        resolved_custom = current_cfg.custom_url
        if resolved_mode == "custom":
            raw_custom = custom_url if custom_url is not None else current_cfg.custom_url
            resolved_custom = validate_custom_url(raw_custom)
        elif custom_url is not None and custom_url.strip():
            resolved_custom = validate_custom_url(custom_url)

        saved_cfg = self._config_store.save(
            RemoteAccessConfig(
                mode=resolved_mode,
                lan_port=resolved_port,
                custom_url=resolved_custom,
                username=current_cfg.username,
                auto_start=current_cfg.auto_start,
            )
        )

        with self._lock:
            if self._app is None:
                raise RemoteAccessError(
                    "O aplicativo HTTP ainda não está pronto para acesso remoto.",
                    code="remote_app_not_bound",
                )
            self._stop_locked()
            self._generation += 1
            gen = self._generation
            self._error = None
            self._public_url = None
            self._local_bind_url = None
            self._download_progress = None
            self._started_at = None

        if saved_cfg.mode == "lan":
            self._start_lan(saved_cfg, gen)
            return self.status()

        if saved_cfg.mode == "custom":
            self._start_custom(saved_cfg, gen)
            return self.status()

        # Cloudflare Quick Tunnel: run download + startup in background so HTTP responds immediately.
        with self._lock:
            has_bin = self._find_binary(self._bin_dir) is not None
            self._state = "starting" if has_bin else "downloading"
            self._download_progress = None if has_bin else 0.0
            worker = threading.Thread(
                target=self._start_cloudflare_worker,
                args=(gen,),
                name="orin-remote-access-starter",
                daemon=True,
            )
            self._worker_thread = worker
            worker.start()

        return self.status()

    def _start_lan(self, cfg: RemoteAccessConfig, gen: int) -> None:
        lan_ip = self._lan_ip_detector()
        if not lan_ip:
            raise RemoteAccessError(
                "Não foi possível detectar um endereço IP na rede Wi-Fi/LAN local.",
                code="lan_ip_not_found",
            )
        server = self._server_factory(self._app, host="0.0.0.0", port=cfg.lan_port)
        actual_port = server.start()
        with self._lock:
            if gen != self._generation:
                server.stop()
                return
            self._server = server
            self._local_bind_url = f"http://0.0.0.0:{actual_port}"
            self._public_url = f"http://{lan_ip}:{actual_port}"
            self._state = "running"
            self._started_at = datetime.now(UTC).isoformat()

    def _start_custom(self, cfg: RemoteAccessConfig, gen: int) -> None:
        assert cfg.custom_url is not None
        server = self._server_factory(self._app, host="127.0.0.1", port=cfg.lan_port)
        actual_port = server.start()
        with self._lock:
            if gen != self._generation:
                server.stop()
                return
            self._server = server
            self._local_bind_url = f"http://127.0.0.1:{actual_port}"
            self._public_url = cfg.custom_url
            self._state = "running"
            self._started_at = datetime.now(UTC).isoformat()

    def _start_cloudflare_worker(self, gen: int) -> None:
        server: RemoteAccessServer | None = None
        tunnel: CloudflaredTunnelProcess | None = None
        try:
            def _on_progress(progress: float | None) -> None:
                with self._lock:
                    if gen == self._generation and self._state == "downloading":
                        self._download_progress = progress

            binary = self._ensure_binary(self._bin_dir, on_progress=_on_progress)
            with self._lock:
                if gen != self._generation:
                    return
                self._state = "starting"
                self._download_progress = None

            server = self._server_factory(self._app, host="127.0.0.1", port=0)
            actual_port = server.start()
            target_url = f"http://127.0.0.1:{actual_port}"

            with self._lock:
                if gen != self._generation:
                    server.stop()
                    return
                self._server = server
                self._local_bind_url = target_url

            def _on_tunnel_exit(code: int | None, detail: str | None) -> None:
                with self._lock:
                    if gen != self._generation:
                        return
                    self._state = "error"
                    self._public_url = None
                    self._error = (
                        f"O túnel Cloudflare encerrou inesperadamente (código {code})."
                        + (f" {detail}" if detail else "")
                    )
                    if self._server is not None:
                        self._server.stop()
                        self._server = None

            tunnel = self._tunnel_factory(binary, target_url, on_exit=_on_tunnel_exit)
            public_url = tunnel.start()

            if self._reachability_probe is not None:
                reachable = self._reachability_probe(
                    public_url,
                    is_alive=lambda: bool(getattr(tunnel, "is_alive", True)),
                    should_abort=lambda: gen != self._generation,
                )
                if not reachable:
                    _log.info(
                        "Cloudflare tunnel %s did not answer /healthz within probe window; continuing while tunnel is alive",
                        public_url,
                    )

            with self._lock:
                if gen != self._generation:
                    tunnel.stop()
                    server.stop()
                    return
                if not getattr(tunnel, "is_alive", True):
                    tunnel.stop()
                    server.stop()
                    raise RemoteAccessError(
                        "O túnel Cloudflare encerrou antes de ficar acessível.",
                        code="cloudflared_exited_early",
                    )
                self._tunnel = tunnel
                self._public_url = public_url
                self._state = "running"
                self._error = None
                self._started_at = datetime.now(UTC).isoformat()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Cloudflare remote access startup failed: %s", exc)
            if tunnel is not None:
                tunnel.stop()
            if server is not None:
                server.stop()
            with self._lock:
                if gen != self._generation:
                    return
                self._server = None
                self._tunnel = None
                self._public_url = None
                self._local_bind_url = None
                self._download_progress = None
                self._state = "error"
                self._error = exc.message if isinstance(exc, RemoteAccessError) else str(exc)

    def stop(self) -> dict[str, object]:
        with self._lock:
            self._generation += 1
            self._stop_locked()
            self._state = "stopped"
            self._public_url = None
            self._local_bind_url = None
            self._download_progress = None
            self._error = None
            self._started_at = None
        return self.status()

    def _stop_locked(self) -> None:
        tunnel, self._tunnel = self._tunnel, None
        server, self._server = self._server, None
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:
                pass
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass

    def shutdown(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    def create_pairing_code(self, *, scopes: Sequence[str] | None = None) -> dict[str, object]:
        origin = self.active_public_origin()
        if not origin:
            raise RemoteAccessError(
                "Ative o acesso remoto antes de gerar o QR Code de pareamento.",
                code="remote_access_not_running",
            )
        issued = self._accounts.devices.create_pairing_code(
            FIRST_USER_ID,
            server_url=origin,
            scopes=scopes,
            is_admin=False,
        )
        return issued.public()

    def list_devices(self) -> list[dict[str, object]]:
        return [item.public() for item in self._accounts.devices.list_for_user(FIRST_USER_ID)]

    def revoke_device(self, device_id: str) -> bool:
        return self._accounts.devices.revoke_device(FIRST_USER_ID, device_id)


__all__ = ["DEFAULT_LAN_PORT", "RemoteAccessManager"]
