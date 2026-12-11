"""Distro provisioning, asset staging, password management, ownership marker, and wsl.conf integrity."""
from __future__ import annotations

import hashlib
import io
import logging
import os
import queue
import re
import secrets
import subprocess
import sys
import tarfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from agentos.installation import orin_paths

from .models import (
    DEFAULT_DISTRO,
    LINUX_USER,
    OWNER_FILE,
    PROVISION_VERSION,
    PROVISION_VERSION_FILE,
    STAGING_DIR,
    OrinPcError,
    OrinPcWslError,
    PcInstallProgress,
    PcUnavailableReason,
    validate_password,
)
from .wsl import WslCommandResult, WslRunner, WslVersionInfo, decode_wsl_output, is_wsl_version_supported

logger = logging.getLogger(__name__)

DEFAULT_ASSETS_DIR = Path(__file__).parent / "assets"
EXECUTABLE_ASSETS = frozenset({"orin-pc-agent", "orin-pc-chromium", "provision.sh"})
_PROGRESS_RE = re.compile(r"^ORIN_PC_PROGRESS\s+(\d{1,3})\s+([A-Za-z0-9_.-]+)(?:\s+(.*))?$")
HEARTBEAT_LINE = "ORIN_PC_HEARTBEAT"

DEFAULT_PROVISION_TOTAL_TIMEOUT = 45 * 60.0
DEFAULT_PROVISION_IDLE_TIMEOUT = 10 * 60.0
DEFAULT_WSL_INSTALL_TIMEOUT = 900.0
INITIAL_OWNER_WRITE_TIMEOUT = 60.0
INITIAL_OWNER_WRITE_ATTEMPTS = 3
INITIAL_OWNER_RETRY_DELAY = 1.0
_MAX_STDERR_BYTES = 65536
_MAX_INSTALL_OUTPUT_BYTES = 65536

_PHASE_MESSAGES: dict[str, str] = {
    "starting": "Preparando instalação",
    "wsl_install": "Instalando Debian no WSL2",
    "staging": "Enviando arquivos de configuração",
    "init": "Preparando o Linux",
    "update": "Atualizando a lista de pacotes",
    "upgrade": "Aplicando atualizações de segurança",
    "tools": "Instalando servidor de tela e ferramentas",
    "desktop": "Instalando o ambiente gráfico",
    "browser": "Instalando o navegador",
    "vscode_repo": "Instalando o VS Code",
    "locale_user": "Configurando idioma e usuário",
    "assets": "Instalando os componentes do Orin",
    "apt": "Atualizando lista de pacotes",
    "packages": "Instalando ambiente gráfico e ferramentas",
    "vscode": "Configurando o VS Code",
    "user": "Configurando usuário Linux",
    "xfce": "Configurando área de trabalho",
    "chromium": "Configurando navegador",
    "wsl_conf": "Aplicando isolamento da distro",
    "password": "Definindo senha do usuário",
    "finalize": "Finalizando instalação",
    "done": "Instalação concluída",
}


_PROVISION_RANGE = (0.12, 0.90)


def _taskkill_executable() -> str:
    """Resolve Windows taskkill.exe strictly from SystemRoot (never shutil.which / CWD)."""
    system_root = (os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows").strip()
    if not system_root:
        system_root = r"C:\Windows"
    return f"{system_root.rstrip('\\/')}\\System32\\taskkill.exe"


def _kill_process_tree(proc: object) -> None:
    """Terminate a spawned process and (on Windows for real Popen) its child process tree.

    Deliberately does NOT close proc.stdout/stderr on the caller thread (B2): killing the process
    causes reader threads to receive EOF and close their streams cleanly without blocking the caller.
    """
    if isinstance(proc, subprocess.Popen) and sys.platform == "win32":
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            taskkill = _taskkill_executable()
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                subprocess.run(
                    [taskkill, "/PID", str(pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    shell=False,
                    creationflags=creationflags,
                )
            except Exception:  # noqa: BLE001
                logger.debug("orin_pc: taskkill failed for pid=%s", pid, exc_info=True)
    kill_fn = getattr(proc, "kill", None)
    if callable(kill_fn):
        try:
            kill_fn()
        except OSError:
            pass


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def read_asset_bytes_lf(path: Path) -> bytes:
    """Read an asset file normalizing CRLF to LF so Linux scripts never break on Windows checkouts."""
    raw = path.read_bytes()
    return raw.replace(b"\r\n", b"\n")


def build_assets_tar(assets_dir: Path) -> bytes:
    """Pack ``assets_dir`` into an in-memory tar archive preserving LF and executable modes."""
    root = Path(assets_dir)
    if not root.is_dir():
        raise OrinPcError(
            "assets_missing",
            "Os arquivos internos de provisionamento do Orin PC não foram encontrados.",
            status_code=500,
        )

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        entries = sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix())
        for entry in entries:
            rel_parts = entry.relative_to(root).parts
            if any(part == "__pycache__" or part.endswith(".pyc") for part in rel_parts):
                continue
            arcname = entry.relative_to(root).as_posix()
            info = tarfile.TarInfo(name=arcname)
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            if entry.is_dir():
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
            elif entry.is_file():
                data = read_asset_bytes_lf(entry)
                info.size = len(data)
                info.mode = 0o755 if entry.name in EXECUTABLE_ASSETS else 0o644
                archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def expected_wsl_conf_bytes(assets_dir: Path | None = None) -> bytes:
    root = Path(assets_dir) if assets_dir is not None else DEFAULT_ASSETS_DIR
    path = root / "wsl.conf"
    if not path.is_file():
        raise OrinPcError(
            "assets_missing",
            "O arquivo wsl.conf de referência do Orin PC não foi encontrado.",
            status_code=500,
        )
    return read_asset_bytes_lf(path)


def expected_wsl_conf_sha256(assets_dir: Path | None = None) -> str:
    return hashlib.sha256(expected_wsl_conf_bytes(assets_dir)).hexdigest()


def parse_progress_line(line: str) -> PcInstallProgress | None:
    """Parse ``ORIN_PC_PROGRESS <0-100> <phase> [message]`` emitted by provision.sh."""
    match = _PROGRESS_RE.match(line.strip())
    if not match:
        return None
    percent_raw, phase, extra_msg = match.groups()
    percent = max(0, min(100, int(percent_raw)))
    message = (extra_msg or "").strip() or _PHASE_MESSAGES.get(phase, phase)
    return PcInstallProgress(progress=percent / 100.0, phase=phase, message=message)


def _raise_for_wsl_unavailable(reason: PcUnavailableReason) -> None:
    if reason is PcUnavailableReason.WSL_MISSING:
        raise OrinPcError(
            "wsl_missing",
            "WSL não está instalado neste Windows. Instale o WSL2 para usar o Orin PC.",
            status_code=503,
        )
    if reason is PcUnavailableReason.WSL_OUTDATED:
        raise OrinPcError(
            "wsl_outdated",
            "É necessário WSL versão 2.4.4 ou superior. Execute 'wsl --update' e tente novamente.",
            status_code=503,
        )
    if reason is PcUnavailableReason.WSL_TIMEOUT:
        raise OrinPcError(
            "wsl_timeout",
            "O WSL não respondeu dentro do tempo limite.",
            status_code=504,
        )
    raise OrinPcError(
        reason.value,
        "O WSL está indisponível no momento.",
        status_code=503,
    )


class Provisioner:
    """Installs, provisions, reprovisions, and hardens the dedicated WSL2 distro."""

    def __init__(
        self,
        runner: WslRunner,
        *,
        distro: str = DEFAULT_DISTRO,
        disk_dir: Path | None = None,
        data_dir: Path | None = None,
        assets_dir: Path | None = None,
        owner_id: str | None = None,
        provision_total_timeout: float = DEFAULT_PROVISION_TOTAL_TIMEOUT,
        provision_idle_timeout: float = DEFAULT_PROVISION_IDLE_TIMEOUT,
    ) -> None:
        self._runner = runner
        self._distro = distro
        if data_dir is not None:
            resolved_data = Path(data_dir)
        elif disk_dir is not None:
            resolved_data = Path(disk_dir).parent
        else:
            resolved_data = orin_paths().data / "orin-pc"
        self._data_dir = resolved_data
        self._disk_dir = Path(disk_dir) if disk_dir is not None else resolved_data / "disk"
        self._assets_dir = Path(assets_dir) if assets_dir is not None else DEFAULT_ASSETS_DIR
        self._explicit_owner_id = owner_id.strip() if isinstance(owner_id, str) and owner_id.strip() else None
        self._owner_lock = threading.Lock()
        self._provision_total_timeout = max(0.05, float(provision_total_timeout))
        self._provision_idle_timeout = max(0.05, float(provision_idle_timeout))
        self._proc_lock = threading.Lock()
        self._active_proc: subprocess.Popen[bytes] | None = None

    @property
    def distro(self) -> str:
        return self._distro

    @property
    def disk_dir(self) -> Path:
        return self._disk_dir

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def assets_dir(self) -> Path:
        return self._assets_dir

    @property
    def owner_id_path(self) -> Path:
        return self._data_dir / "owner_id"

    def get_owner_id(self) -> str:
        """Return the persistent installation owner ID used for ``/etc/orin-pc/owner``.

        Only generates a new ID when the local file does not exist (``FileNotFoundError``).
        Other ``OSError`` failures propagate as ``OrinPcError("owner_marker_failed")`` so a
        transient I/O or permission error never orphans an existing distro (N5).
        """
        if self._explicit_owner_id is not None:
            return self._explicit_owner_id
        with self._owner_lock:
            path = self.owner_id_path
            try:
                existing = path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                existing = ""
            except OSError as exc:
                raise OrinPcError(
                    "owner_marker_failed",
                    f"Não foi possível ler o identificador de propriedade local do Orin PC: {exc}",
                    status_code=500,
                ) from exc
            if existing:
                return existing
            new_id = uuid.uuid4().hex
            try:
                _write_text_atomic(path, new_id + "\n")
            except OSError as exc:
                raise OrinPcError(
                    "owner_marker_failed",
                    f"Não foi possível gravar o identificador de propriedade local do Orin PC: {exc}",
                    status_code=500,
                ) from exc
            return new_id

    def read_owner_id(self) -> str | None:
        """Read ``/etc/orin-pc/owner`` from the distro, returning None if absent.

        Propagates ``OrinPcWslError`` (e.g. ``wsl_timeout``) so a slow or hung WSL never
        masquerades as ``distro_not_owned`` or ``distro_unrecognized`` (N5).
        """
        res = self._runner.run(
            ["-d", self._distro, "-u", "root", "--exec", "/bin/cat", OWNER_FILE],
            timeout=10.0,
        )
        if res.returncode != 0:
            return None
        raw = res.stdout.strip()
        return raw or None

    def write_owner_id(
        self,
        owner_id: str | None = None,
        *,
        timeout: float = 15.0,
        attempts: int = 1,
        retry_delay: float = INITIAL_OWNER_RETRY_DELAY,
    ) -> str:
        """Persist the installation owner marker at ``/etc/orin-pc/owner`` (root, 0644)."""
        oid = (owner_id or self.get_owner_id()).strip()
        total_attempts = max(1, int(attempts))
        last_exc: OrinPcError | None = None
        for attempt in range(total_attempts):
            try:
                res = self._runner.run(
                    [
                        "-d",
                        self._distro,
                        "-u",
                        "root",
                        "--exec",
                        "/bin/sh",
                        "-c",
                        "/bin/mkdir -p /etc/orin-pc && /bin/cat > /etc/orin-pc/owner && /bin/chmod 0644 /etc/orin-pc/owner",
                    ],
                    input=(oid + "\n").encode("utf-8"),
                    timeout=timeout,
                )
            except OrinPcWslError as exc:
                last_exc = exc
                if attempt + 1 < total_attempts:
                    logger.warning(
                        "orin_pc: write_owner_id attempt %d/%d failed (%s); retrying",
                        attempt + 1,
                        total_attempts,
                        exc.code,
                    )
                    if retry_delay > 0:
                        time.sleep(retry_delay)
                    continue
                raise
            if res.returncode == 0:
                return oid
            last_exc = OrinPcError(
                "owner_marker_failed",
                "Não foi possível gravar o marcador de propriedade na distro do Orin PC.",
                status_code=500,
            )
            if attempt + 1 < total_attempts:
                logger.warning(
                    "orin_pc: write_owner_id attempt %d/%d returned %s; retrying",
                    attempt + 1,
                    total_attempts,
                    res.returncode,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay)
        assert last_exc is not None
        raise last_exc

    def verify_ownership(self, *, allow_unrecognized: bool = False) -> None:
        """Ensure the distro belongs to this Orin installation (Contract 2 / N5).

        - Matching ``/etc/orin-pc/owner`` -> allowed.
        - Different ``/etc/orin-pc/owner`` -> always raises 409 ``distro_not_owned``.
        - Missing ``/etc/orin-pc/owner`` AND ``/opt/orin-pc/PROVISION_VERSION`` exists ->
          adopts the distro by writing ``/etc/orin-pc/owner`` and allows the operation.
        - Missing both -> raises 409 ``distro_unrecognized`` unless ``allow_unrecognized=True``.
        """
        expected = self.get_owner_id()
        actual = self.read_owner_id()
        if actual == expected:
            return
        if actual is not None:
            raise OrinPcError(
                "distro_not_owned",
                f"A distro '{self._distro}' não pertence a esta instalação do Orin.",
                status_code=409,
            )
        installed_version = self.read_installed_provision_version(propagate_wsl_error=True)
        if installed_version is not None:
            logger.info(
                "orin_pc: adopting distro '%s' (PROVISION_VERSION=%s) with owner marker",
                self._distro,
                installed_version,
            )
            self.write_owner_id(expected)
            return
        if allow_unrecognized:
            return
        raise OrinPcError(
            "distro_unrecognized",
            (
                f"A distro '{self._distro}' já existe no WSL mas não possui marcador nem "
                "provisionamento do Orin PC."
            ),
            status_code=409,
        )

    def write_provision_version(self, version: int = PROVISION_VERSION) -> None:
        """Write ``/opt/orin-pc/PROVISION_VERSION`` (called only after password setup succeeds)."""
        res = self._runner.run(
            [
                "-d",
                self._distro,
                "-u",
                "root",
                "--exec",
                "/bin/sh",
                "-c",
                (
                    "/bin/mkdir -p /opt/orin-pc "
                    "&& /bin/cat > /opt/orin-pc/PROVISION_VERSION "
                    "&& /bin/chmod 0644 /opt/orin-pc/PROVISION_VERSION"
                ),
            ],
            input=f"{int(version)}\n".encode("utf-8"),
            timeout=15.0,
        )
        if res.returncode != 0:
            raise OrinPcError(
                "provision_version_failed",
                "Não foi possível registrar a versão de provisionamento do Orin PC.",
                status_code=500,
            )

    def cancel(self) -> None:
        """Terminate any active provisioning subprocess tree immediately."""
        with self._proc_lock:
            proc = self._active_proc
        if proc is not None:
            _kill_process_tree(proc)

    def check_wsl(self) -> tuple[WslVersionInfo, PcUnavailableReason | None]:
        """Verify WSL presence and minimum supported version (>= 2.4.4)."""
        try:
            info = self._runner.get_version()
        except OrinPcWslError as exc:
            if exc.code == "wsl_missing":
                return WslVersionInfo(wsl_version=None, version_tuple=None), PcUnavailableReason.WSL_MISSING
            if exc.code == "wsl_timeout":
                return WslVersionInfo(wsl_version=None, version_tuple=None), PcUnavailableReason.WSL_TIMEOUT
            if exc.code == "wsl_version_failed":
                return WslVersionInfo(wsl_version=None, version_tuple=None), PcUnavailableReason.WSL_OUTDATED
            return WslVersionInfo(wsl_version=None, version_tuple=None), PcUnavailableReason.WSL_UNAVAILABLE
        if info.version_tuple is None:
            return info, PcUnavailableReason.WSL_OUTDATED
        if not is_wsl_version_supported(info.version_tuple):
            return info, PcUnavailableReason.WSL_OUTDATED
        return info, None

    def install(
        self,
        password: str,
        progress_cb: Callable[[PcInstallProgress], None] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> int:
        """Install Debian distro in WSL2, provision desktop & tools, set password, write version, and harden."""
        validate_password(password)
        _, unavailable = self.check_wsl()
        if unavailable is not None:
            _raise_for_wsl_unavailable(unavailable)

        self._check_cancelled(cancel_event)

        self._disk_dir.mkdir(parents=True, exist_ok=True)
        self._emit(progress_cb, PcInstallProgress(0.05, "wsl_install", _PHASE_MESSAGES["wsl_install"]))

        existing = self._runner.find_distro(self._distro)
        if existing is not None:
            # Only reuse a distro that belongs to this Orin installation (or can be adopted).
            self.verify_ownership()
        else:
            install_res = self._run_wsl_install(cancel_event=cancel_event)
            self._check_cancelled(cancel_event)
            if install_res.returncode != 0:
                detail = (install_res.stderr or install_res.stdout).strip()
                msg = "Falha ao criar a distro Debian no WSL2."
                if detail:
                    msg = f"{msg} ({detail[:240]})"
                raise OrinPcError("wsl_install_failed", msg, status_code=500)
            self.write_owner_id(
                timeout=INITIAL_OWNER_WRITE_TIMEOUT,
                attempts=INITIAL_OWNER_WRITE_ATTEMPTS,
                retry_delay=INITIAL_OWNER_RETRY_DELAY,
            )

        self._check_cancelled(cancel_event)
        self._stage_and_provision(progress_cb, cancel_event=cancel_event)
        self._check_cancelled(cancel_event)

        # Order invariant: password -> PROVISION_VERSION -> terminate.
        self._emit(progress_cb, PcInstallProgress(0.92, "password", _PHASE_MESSAGES["password"]))
        self.set_password(password)
        self._check_cancelled(cancel_event)

        self._emit(progress_cb, PcInstallProgress(0.96, "finalize", _PHASE_MESSAGES["finalize"]))
        self.write_owner_id()
        self.write_provision_version(PROVISION_VERSION)
        # No sparse VHDX: WSL 2.6 disables it "due to potential data corruption" and only allows it with
        # --allow-unsafe, which the Orin never passes for the person's disk.

        term_res = self._runner.terminate(self._distro)
        if term_res.returncode != 0:
            logger.warning(
                "orin_pc: wsl --terminate returned %s after install for %s",
                term_res.returncode,
                self._distro,
            )

        self._emit(progress_cb, PcInstallProgress(1.0, "done", _PHASE_MESSAGES["done"]))
        return PROVISION_VERSION

    def reprovision(
        self,
        progress_cb: Callable[[PcInstallProgress], None] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> int:
        """Re-apply assets and provision.sh onto an already installed distro."""
        _, unavailable = self.check_wsl()
        if unavailable is not None:
            _raise_for_wsl_unavailable(unavailable)
        self.verify_ownership()
        self._stage_and_provision(progress_cb, cancel_event=cancel_event)
        self._check_cancelled(cancel_event)
        self.write_provision_version(PROVISION_VERSION)
        self._runner.terminate(self._distro)
        self._emit(progress_cb, PcInstallProgress(1.0, "done", _PHASE_MESSAGES["done"]))
        return PROVISION_VERSION

    def set_password(self, password: str) -> None:
        """Set Linux password for user ``orin`` via ``chpasswd`` stdin only."""
        validate_password(password)
        payload = f"{LINUX_USER}:{password}\n".encode("utf-8")
        try:
            res = self._runner.run(
                ["-d", self._distro, "-u", "root", "--exec", "/usr/sbin/chpasswd"],
                input=payload,
                timeout=30.0,
            )
        except OrinPcWslError as exc:
            # Never propagate raw command details that could reflect stdin.
            raise OrinPcError(
                exc.code,
                "Não foi possível atualizar a senha do Orin PC.",
                status_code=exc.status_code,
            ) from None
        if res.returncode != 0:
            raise OrinPcError(
                "password_update_failed",
                "Não foi possível definir a senha do usuário no Orin PC.",
                status_code=500,
            )

    def ensure_wsl_conf(self, *, terminate_on_restore: bool = True) -> bool:
        """Check ``/etc/wsl.conf`` sha256 against the bundled asset; restore if altered.

        When ``terminate_on_restore`` is False (reattaching to a live desktop), the file is
        restored on disk for the next start without terminating the running session.
        """
        expected_bytes = expected_wsl_conf_bytes(self._assets_dir)
        expected_hash = hashlib.sha256(expected_bytes).hexdigest()

        check = self._runner.run(
            ["-d", self._distro, "-u", "root", "--exec", "/usr/bin/sha256sum", "/etc/wsl.conf"],
            timeout=15.0,
        )
        if check.returncode == 0:
            tokens = check.stdout.strip().split()
            if tokens and tokens[0].lower() == expected_hash:
                return False

        rewrite = self._runner.run(
            [
                "-d",
                self._distro,
                "-u",
                "root",
                "--exec",
                "/bin/sh",
                "-c",
                "/bin/cat > /etc/wsl.conf && /bin/chmod 0644 /etc/wsl.conf",
            ],
            input=expected_bytes,
            timeout=15.0,
        )
        if rewrite.returncode != 0:
            raise OrinPcError(
                "wsl_conf_restore_failed",
                "Não foi possível restaurar /etc/wsl.conf na distro do Orin PC.",
                status_code=500,
            )
        if terminate_on_restore:
            self._runner.terminate(self._distro)
        return True

    def ensure_x11_dir(self) -> None:
        """Ensure ``/tmp/.X11-unix`` exists with sticky world-writable permissions (1777)."""
        res = self._runner.run(
            [
                "-d",
                self._distro,
                "-u",
                "root",
                "--exec",
                "/bin/sh",
                "-c",
                "/bin/mkdir -p /tmp/.X11-unix && /bin/chmod 1777 /tmp/.X11-unix",
            ],
            timeout=15.0,
        )
        if res.returncode != 0:
            raise OrinPcError(
                "x11_dir_failed",
                "Não foi possível preparar /tmp/.X11-unix na distro do Orin PC.",
                status_code=500,
            )

    def read_installed_provision_version(self, *, propagate_wsl_error: bool = False) -> int | None:
        """Read ``/opt/orin-pc/PROVISION_VERSION`` from the distro, returning None if absent."""
        try:
            res = self._runner.run(
                ["-d", self._distro, "-u", "root", "--exec", "/bin/cat", PROVISION_VERSION_FILE],
                timeout=10.0,
            )
        except OrinPcWslError:
            if propagate_wsl_error:
                raise
            return None
        if res.returncode != 0:
            return None
        raw = res.stdout.strip()
        try:
            return int(raw)
        except ValueError:
            return None

    def _terminate_best_effort(self) -> None:
        """Terminate the WSL distro after killing a provisioning process to stop orphan apt/dpkg (N3)."""
        try:
            self._runner.terminate(self._distro, timeout=15.0)
        except Exception:  # noqa: BLE001
            logger.debug("orin_pc: best-effort terminate failed for %s", self._distro, exc_info=True)

    @staticmethod
    def _drain_stream(stream: object, buf: bytearray, max_bytes: int) -> None:
        if stream is None:
            return
        try:
            read_fn = getattr(stream, "read", None)
            if not callable(read_fn):
                return
            while True:
                chunk = read_fn(4096)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    del buf[: len(buf) - max_bytes]
        except (OSError, ValueError):
            pass
        finally:
            close_fn = getattr(stream, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:  # noqa: BLE001
                    pass

    def _run_wsl_install(
        self,
        *,
        cancel_event: threading.Event | None = None,
        timeout: float = DEFAULT_WSL_INSTALL_TIMEOUT,
    ) -> WslCommandResult:
        """Run ``wsl.exe --install Debian ...`` via ``spawn`` so cancel_event can abort it (N4)."""
        self._check_cancelled(cancel_event)
        proc = self._runner.spawn(
            [
                "--install",
                "Debian",
                "--name",
                self._distro,
                "--location",
                str(self._disk_dir),
                "--no-launch",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with self._proc_lock:
            self._active_proc = proc

        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_thread = threading.Thread(
            target=self._drain_stream,
            args=(proc.stdout, stdout_buf, _MAX_INSTALL_OUTPUT_BYTES),
            daemon=True,
            name="orin-pc-wsl-install-stdout",
        )
        stderr_thread = threading.Thread(
            target=self._drain_stream,
            args=(proc.stderr, stderr_buf, _MAX_INSTALL_OUTPUT_BYTES),
            daemon=True,
            name="orin-pc-wsl-install-stderr",
        )
        stdout_thread.start()
        stderr_thread.start()

        deadline = time.monotonic() + max(0.05, float(timeout))
        returncode: int | None = None
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_process_tree(proc)
                    self._terminate_best_effort()
                    raise OrinPcError(
                        "install_cancelled",
                        "A instalação do Orin PC foi cancelada.",
                        status_code=409,
                    )

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_process_tree(proc)
                    self._terminate_best_effort()
                    raise OrinPcError(
                        "install_timeout",
                        "O download e a criação da distro Debian no WSL2 excederam o tempo limite.",
                        status_code=504,
                    )

                polled = proc.poll()
                if polled is not None:
                    returncode = polled
                    break

                wait_slice = min(0.2, remaining)
                try:
                    waited = proc.wait(timeout=wait_slice)
                except subprocess.TimeoutExpired:
                    continue
                if waited is not None:
                    returncode = waited
                    break

            if cancel_event is not None and cancel_event.is_set():
                self._terminate_best_effort()
                raise OrinPcError(
                    "install_cancelled",
                    "A instalação do Orin PC foi cancelada.",
                    status_code=409,
                )
        finally:
            with self._proc_lock:
                if self._active_proc is proc:
                    self._active_proc = None
            stdout_thread.join(timeout=2.0)
            stderr_thread.join(timeout=2.0)

        return WslCommandResult(
            returncode=0 if returncode is None else int(returncode),
            stdout=decode_wsl_output(bytes(stdout_buf)),
            stderr=decode_wsl_output(bytes(stderr_buf)),
        )

    def _stage_and_provision(
        self,
        progress_cb: Callable[[PcInstallProgress], None] | None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> None:
        provision_script_path = self._assets_dir / "provision.sh"
        if not provision_script_path.is_file():
            raise OrinPcError(
                "assets_missing",
                "O script provision.sh do Orin PC não foi encontrado.",
                status_code=500,
            )
        tar_bytes = build_assets_tar(self._assets_dir)

        self._emit(progress_cb, PcInstallProgress(0.10, "staging", _PHASE_MESSAGES["staging"]))

        mkdir_res = self._runner.run(
            ["-d", self._distro, "-u", "root", "--exec", "/bin/mkdir", "-p", STAGING_DIR],
            timeout=30.0,
        )
        if mkdir_res.returncode != 0:
            raise OrinPcError(
                "staging_failed",
                "Falha ao criar o diretório de staging na distro do Orin PC.",
                status_code=500,
            )

        untar_res = self._runner.run(
            ["-d", self._distro, "-u", "root", "--exec", "/usr/bin/tar", "-x", "-C", STAGING_DIR],
            input=tar_bytes,
            timeout=60.0,
        )
        if untar_res.returncode != 0:
            raise OrinPcError(
                "staging_failed",
                "Falha ao enviar os arquivos de provisionamento para a distro do Orin PC.",
                status_code=500,
            )

        self._check_cancelled(cancel_event)

        # Execute the staged provision.sh directly with stdin=/dev/null so child commands
        # (apt, gpg, code) never inherit a script pipe as stdin.
        proc = self._runner.spawn(
            ["-d", self._distro, "-u", "root", "--exec", "/bin/sh", f"{STAGING_DIR}/provision.sh"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with self._proc_lock:
            self._active_proc = proc

        stderr_buf = bytearray()
        line_queue: queue.Queue[bytes | None] = queue.Queue()

        def _drain_stderr() -> None:
            self._drain_stream(proc.stderr, stderr_buf, _MAX_STDERR_BYTES)

        def _read_stdout() -> None:
            try:
                if proc.stdout is None:
                    return
                for raw_line in proc.stdout:
                    line_queue.put(raw_line)
            except (OSError, ValueError):
                pass
            finally:
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except Exception:  # noqa: BLE001
                        pass
                line_queue.put(None)

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True, name="orin-pc-provision-stderr")
        stdout_thread = threading.Thread(target=_read_stdout, daemon=True, name="orin-pc-provision-stdout")
        stderr_thread.start()
        stdout_thread.start()

        start_ts = time.monotonic()
        total_deadline = start_ts + self._provision_total_timeout
        last_activity = start_ts
        last_stdout_lines: list[str] = []

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    _kill_process_tree(proc)
                    self._terminate_best_effort()
                    raise OrinPcError(
                        "install_cancelled",
                        "A instalação do Orin PC foi cancelada.",
                        status_code=409,
                    )

                now = time.monotonic()
                remaining_total = total_deadline - now
                remaining_idle = (last_activity + self._provision_idle_timeout) - now
                if remaining_total <= 0:
                    _kill_process_tree(proc)
                    self._terminate_best_effort()
                    raise OrinPcError(
                        "install_timeout",
                        "A instalação do Orin PC excedeu o prazo máximo (45 minutos).",
                        status_code=504,
                    )
                if remaining_idle <= 0:
                    _kill_process_tree(proc)
                    self._terminate_best_effort()
                    raise OrinPcError(
                        "install_timeout",
                        "A instalação do Orin PC ficou sem progresso tempo demais (10 minutos).",
                        status_code=504,
                    )

                wait_slice = min(0.2, remaining_total, remaining_idle)
                try:
                    raw_line = line_queue.get(timeout=wait_slice)
                except queue.Empty:
                    continue

                if raw_line is None:
                    break

                last_activity = time.monotonic()
                text_line = decode_wsl_output(raw_line).strip()
                if not text_line:
                    continue
                if text_line == HEARTBEAT_LINE:
                    continue
                progress = parse_progress_line(text_line)
                if progress is not None:
                    # The script reports 0-100 for itself; the overall install keeps 0-12% for the distro and
                    # staging and 90-100% for the password and finalization, so the bar never moves backwards.
                    self._emit(
                        progress_cb,
                        PcInstallProgress(
                            _PROVISION_RANGE[0] + (_PROVISION_RANGE[1] - _PROVISION_RANGE[0]) * progress.progress,
                            progress.phase,
                            progress.message,
                        ),
                    )
                else:
                    last_stdout_lines.append(text_line)
                    if len(last_stdout_lines) > 10:
                        last_stdout_lines.pop(0)

            if cancel_event is not None and cancel_event.is_set():
                self._terminate_best_effort()
                raise OrinPcError(
                    "install_cancelled",
                    "A instalação do Orin PC foi cancelada.",
                    status_code=409,
                )

            remaining_wait = max(0.05, total_deadline - time.monotonic())
            try:
                returncode = proc.wait(timeout=remaining_wait)
            except Exception as exc:
                _kill_process_tree(proc)
                self._terminate_best_effort()
                raise OrinPcError(
                    "install_timeout",
                    "A instalação do Orin PC excedeu o tempo limite.",
                    status_code=504,
                ) from exc

            if cancel_event is not None and cancel_event.is_set():
                self._terminate_best_effort()
                raise OrinPcError(
                    "install_cancelled",
                    "A instalação do Orin PC foi cancelada.",
                    status_code=409,
                )
        finally:
            with self._proc_lock:
                if self._active_proc is proc:
                    self._active_proc = None
            stderr_thread.join(timeout=2.0)
            stdout_thread.join(timeout=1.0)

        if returncode != 0:
            stderr_text = decode_wsl_output(bytes(stderr_buf)).strip()
            detail = (
                stderr_text.splitlines()[-1]
                if stderr_text
                else (last_stdout_lines[-1] if last_stdout_lines else "")
            )
            msg = f"O provisionamento do Orin PC falhou (código {returncode})."
            if detail:
                msg = f"{msg} {detail[:240]}"
            raise OrinPcError("provision_failed", msg, status_code=500)

    @staticmethod
    def _check_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise OrinPcError(
                "install_cancelled",
                "A instalação do Orin PC foi cancelada.",
                status_code=409,
            )

    @staticmethod
    def _emit(
        progress_cb: Callable[[PcInstallProgress], None] | None,
        progress: PcInstallProgress,
    ) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(progress)
        except Exception:
            logger.debug("orin_pc: progress callback raised", exc_info=True)


__all__ = [
    "DEFAULT_ASSETS_DIR",
    "DEFAULT_PROVISION_IDLE_TIMEOUT",
    "DEFAULT_PROVISION_TOTAL_TIMEOUT",
    "EXECUTABLE_ASSETS",
    "Provisioner",
    "build_assets_tar",
    "expected_wsl_conf_bytes",
    "expected_wsl_conf_sha256",
    "parse_progress_line",
    "read_asset_bytes_lf",
]
