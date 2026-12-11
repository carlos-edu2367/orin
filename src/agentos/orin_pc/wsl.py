"""Safe subprocess wrapper and parsers for Windows wsl.exe."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .models import MIN_WSL_VERSION, OrinPcWslError

_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:\.\d+)?)\b")
_DISTRO_LINE_RE = re.compile(
    r"^\s*(\*)?\s*(.+?)\s+(Running|Stopped|Installing|Uninstalling|Converting)\s+(\d+)\s*$",
    re.IGNORECASE,
)


def wsl_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Minimal secret-free environment for wsl.exe: platform_environment() + WSL_UTF8=1, never WSLENV."""
    # Imported here: agentos.mcp.transport_stdio imports the agent toolset, which imports the Orin PC tools,
    # which import this module (circular at import time).
    from agentos.mcp.transport_stdio import platform_environment

    env = platform_environment(source)
    # Strip any case variant of WSLENV so host env vars never leak into the Linux distro.
    for key in [k for k in env if k.upper() == "WSLENV"]:
        env.pop(key, None)
    env["WSL_UTF8"] = "1"
    return env


def decode_wsl_output(raw: bytes | str) -> str:
    """Decode wsl.exe output defensively (UTF-8 with WSL_UTF8=1, or fallback UTF-16LE)."""
    if isinstance(raw, str):
        return raw.replace("\ufeff", "").replace("\x00", "")
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or (b"\x00" in raw[:200]):
        try:
            text = raw.decode("utf-16", errors="replace")
        except UnicodeError:
            text = raw.decode("utf-16-le", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\ufeff", "").replace("\x00", "")


@dataclass(frozen=True, slots=True)
class WslCommandResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class WslVersionInfo:
    wsl_version: str | None
    version_tuple: tuple[int, ...] | None
    kernel_version: str | None = None
    wslg_version: str | None = None
    windows_version: str | None = None


@dataclass(frozen=True, slots=True)
class WslStatusInfo:
    default_distro: str | None
    default_version: int | None


@dataclass(frozen=True, slots=True)
class WslDistroInfo:
    name: str
    state: str
    version: int
    is_default: bool = False


def parse_version_tuple(version: str | None) -> tuple[int, ...] | None:
    if not version:
        return None
    match = _VERSION_RE.search(version)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_wsl_version_supported(
    version_tuple: tuple[int, ...] | None,
    *,
    minimum: tuple[int, ...] = MIN_WSL_VERSION,
) -> bool:
    if version_tuple is None:
        return False
    length = max(len(version_tuple), len(minimum))
    padded_actual = version_tuple + (0,) * (length - len(version_tuple))
    padded_min = minimum + (0,) * (length - len(minimum))
    return padded_actual >= padded_min


def parse_wsl_version(text: str) -> WslVersionInfo:
    """Parse localized output of ``wsl.exe --version`` (e.g. en-US, pt-BR, es-ES)."""
    clean = decode_wsl_output(text)
    wsl_version: str | None = None
    kernel_version: str | None = None
    wslg_version: str | None = None
    windows_version: str | None = None
    first_version_candidate: str | None = None

    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        label, _, value = line.partition(":")
        label_lower = label.strip().lower()
        match = _VERSION_RE.search(value)
        if not match:
            continue
        ver = match.group(1)
        if first_version_candidate is None:
            first_version_candidate = ver
        if "wslg" in label_lower:
            wslg_version = ver
        elif "wsl" in label_lower and wsl_version is None:
            wsl_version = ver
        elif "kernel" in label_lower and kernel_version is None:
            kernel_version = ver
        elif "windows" in label_lower and windows_version is None:
            windows_version = ver

    if wsl_version is None and first_version_candidate is not None:
        wsl_version = first_version_candidate

    return WslVersionInfo(
        wsl_version=wsl_version,
        version_tuple=parse_version_tuple(wsl_version),
        kernel_version=kernel_version,
        wslg_version=wslg_version,
        windows_version=windows_version,
    )


def parse_wsl_status(text: str) -> WslStatusInfo:
    """Parse localized output of ``wsl.exe --status``."""
    clean = decode_wsl_output(text)
    default_distro: str | None = None
    default_version: int | None = None
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        label, _, value = line.partition(":")
        label_lower = label.strip().lower()
        val = value.strip()
        if not val:
            continue
        if ("distribution" in label_lower or "distribui" in label_lower) and default_distro is None:
            default_distro = val
        elif ("version" in label_lower or "vers" in label_lower) and default_version is None:
            digits = re.search(r"\b(\d+)\b", val)
            if digits:
                default_version = int(digits.group(1))
    return WslStatusInfo(default_distro=default_distro, default_version=default_version)


def parse_wsl_list(text: str) -> list[WslDistroInfo]:
    """Parse output of ``wsl.exe -l -v``."""
    clean = decode_wsl_output(text)
    distros: list[WslDistroInfo] = []
    for raw_line in clean.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        match = _DISTRO_LINE_RE.match(line)
        if not match:
            continue
        star, name, state, version_str = match.groups()
        clean_name = name.strip()
        if not clean_name:
            continue
        distros.append(
            WslDistroInfo(
                name=clean_name,
                state=state.capitalize(),
                version=int(version_str),
                is_default=bool(star),
            )
        )
    return distros


def read_wsl_networking_mode(wslconfig_path: Path | None = None) -> str:
    """Read ``networkingMode`` from ``%USERPROFILE%\\.wslconfig`` (defaults to ``nat``)."""
    if wslconfig_path is None:
        userprofile = os.getenv("USERPROFILE", "").strip()
        base = Path(userprofile) if userprofile else Path.home()
        path = base / ".wslconfig"
    else:
        path = Path(wslconfig_path)
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "nat"

    in_wsl2 = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_wsl2 = line[1:-1].strip().lower() == "wsl2"
            continue
        if not in_wsl2 or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip().lower() == "networkingmode":
            # Strip optional inline comments
            clean_val = value.split("#", 1)[0].split(";", 1)[0].strip().lower()
            if clean_val:
                return clean_val
    return "nat"


_CMD_SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9_./:\\-]+$")


def _system32_path(name: str) -> str:
    import ntpath

    # Windows-only path built with ntpath, so it is the same on every platform the tests run on.
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return ntpath.join(root, "System32", name)


def _detached_start_command(executable: str, args: Sequence[str]) -> str:
    """``cmd.exe /d /c start "" /b <wsl.exe> <args>`` with every argument checked against cmd metacharacters.

    The arguments are Orin's own constants (distro name, Linux user, a fixed command), never model or user input; the
    allowlist refuses anything ``cmd`` could interpret (quotes, ``&``, ``|``, ``<``, ``>``, ``^``, ``%``, spaces).
    """
    wsl = _system32_path("wsl.exe") if executable.lower() in {"wsl", "wsl.exe"} else executable
    for value in (wsl, *args):
        if not _CMD_SAFE_ARG_RE.fullmatch(str(value)):
            raise OrinPcWslError("wsl_exec_failed", "Argumento inválido para o processo do Orin PC.", status_code=500)
    cmd_exe = _system32_path("cmd.exe")
    if not _CMD_SAFE_ARG_RE.fullmatch(cmd_exe):
        raise OrinPcWslError("wsl_exec_failed", "Caminho inválido do cmd.exe.", status_code=500)
    # A literal command line (still shell=False): ``subprocess.list2cmdline`` would escape the empty ``start`` title to
    # ``\"\"``, which ``start`` would read as the program. Every piece is allowlisted above, so nothing needs quoting.
    return " ".join([cmd_exe, "/d", "/c", "start", '""', "/b", wsl, *args])


class WslRunner:
    """Injectable runner for ``wsl.exe`` with shell=False, minimal env, and CREATE_NO_WINDOW."""

    def __init__(
        self,
        executable: str = "wsl.exe",
        *,
        env_provider: Callable[[], dict[str, str]] = wsl_environment,
        wslconfig_path: Path | None = None,
    ) -> None:
        self._executable = executable
        self._env_provider = env_provider
        self._wslconfig_path = wslconfig_path

    @property
    def executable(self) -> str:
        return self._executable

    def _creationflags(self) -> int:
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0

    def _env(self) -> dict[str, str]:
        return self._env_provider()

    def run(
        self,
        args: Sequence[str],
        *,
        input: bytes | str | None = None,  # noqa: A002
        timeout: float | None = 30.0,
    ) -> WslCommandResult:
        stdin_bytes: bytes | None
        if isinstance(input, str):
            stdin_bytes = input.encode("utf-8")
        else:
            stdin_bytes = input
        cmd = [self._executable, *args]
        try:
            completed = subprocess.run(
                cmd,
                input=stdin_bytes,
                capture_output=True,
                shell=False,
                env=self._env(),
                timeout=timeout,
                check=False,
                creationflags=self._creationflags(),
            )
        except FileNotFoundError as exc:
            raise OrinPcWslError(
                "wsl_missing",
                "WSL (wsl.exe) não foi encontrado neste computador.",
                status_code=503,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise OrinPcWslError(
                "wsl_timeout",
                f"Comando WSL excedeu o tempo limite ({timeout}s).",
                status_code=504,
            ) from exc
        except OSError as exc:
            raise OrinPcWslError(
                "wsl_exec_failed",
                f"Falha ao executar wsl.exe: {exc}",
                status_code=503,
            ) from exc
        return WslCommandResult(
            returncode=completed.returncode,
            stdout=decode_wsl_output(completed.stdout),
            stderr=decode_wsl_output(completed.stderr),
        )

    def spawn(
        self,
        args: Sequence[str],
        *,
        stdin: int | None = subprocess.PIPE,
        stdout: int | None = subprocess.PIPE,
        stderr: int | None = subprocess.DEVNULL,
    ) -> subprocess.Popen[bytes]:
        cmd = [self._executable, *args]
        try:
            return subprocess.Popen(
                cmd,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                shell=False,
                env=self._env(),
                creationflags=self._creationflags(),
            )
        except FileNotFoundError as exc:
            raise OrinPcWslError(
                "wsl_missing",
                "WSL (wsl.exe) não foi encontrado neste computador.",
                status_code=503,
            ) from exc
        except OSError as exc:
            raise OrinPcWslError(
                "wsl_exec_failed",
                f"Falha ao iniciar processo wsl.exe: {exc}",
                status_code=503,
            ) from exc

    def spawn_detached(self, args: Sequence[str]) -> int:
        """Start ``wsl.exe`` outside Orin's Job Object, with no pipes, so it outlives Orin.

        Used only for the keep-alive client that holds the distro running when the person chose to keep the PC on after
        closing Orin (WSL stops an instance once no ``wsl.exe`` client holds it). Returns the PID of the process started
        (on Windows, the short-lived ``cmd.exe``); callers find the client inside the distro, not by PID.
        """
        cmd: str | list[str] = [self._executable, *args]
        base_flags = self._creationflags()
        if os.name == "nt":
            # Breakaway only escapes the Job Object. Orin also stops with ``taskkill /T`` (launcher/state.py), which walks
            # the parent-PID tree, so ``wsl.exe`` is started through a ``cmd.exe start`` that exits at once: the client
            # is then left without a live parent and outside every tree Orin kills.
            cmd = _detached_start_command(self._executable, args)
            base_flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
            breakaway = int(getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000))
            attempts = (base_flags | breakaway, base_flags)
        else:
            attempts = (base_flags,)
        last_error: OSError | None = None
        for flags in attempts:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                    env=self._env(),
                    creationflags=flags,
                    close_fds=True,
                )
                return int(proc.pid)
            except FileNotFoundError as exc:
                raise OrinPcWslError(
                    "wsl_missing",
                    "WSL (wsl.exe) não foi encontrado neste computador.",
                    status_code=503,
                ) from exc
            except OSError as exc:  # a job without BREAKAWAY_OK refuses the first attempt; retry inside the job
                last_error = exc
        raise OrinPcWslError(
            "wsl_exec_failed",
            f"Falha ao iniciar processo wsl.exe: {last_error}",
            status_code=503,
        )

    def get_version(self, *, timeout: float = 10.0) -> WslVersionInfo:
        result = self.run(["--version"], timeout=timeout)
        if result.returncode != 0:
            # Older in-box WSL 1 or unconfigured WSL fails on --version.
            combined = f"{result.stdout}\n{result.stderr}".strip()
            parsed = parse_wsl_version(combined)
            if parsed.wsl_version is not None:
                return parsed
            raise OrinPcWslError(
                "wsl_version_failed",
                "Não foi possível consultar a versão do WSL. Instale ou atualize o WSL.",
                status_code=503,
            )
        return parse_wsl_version(result.stdout)

    def get_status(self, *, timeout: float = 10.0) -> WslStatusInfo:
        result = self.run(["--status"], timeout=timeout)
        return parse_wsl_status(result.stdout or result.stderr)

    def list_distros(self, *, timeout: float = 10.0) -> list[WslDistroInfo]:
        result = self.run(["-l", "-v"], timeout=timeout)
        if result.returncode != 0:
            # wsl -l -v returns non-zero when no distributions are installed.
            parsed = parse_wsl_list(result.stdout)
            return parsed
        return parse_wsl_list(result.stdout)

    def find_distro(self, name: str, *, timeout: float = 10.0) -> WslDistroInfo | None:
        target = name.strip().lower()
        for distro in self.list_distros(timeout=timeout):
            if distro.name.lower() == target:
                return distro
        return None

    def networking_mode(self) -> str:
        return read_wsl_networking_mode(self._wslconfig_path)

    def terminate(self, distro: str, *, timeout: float = 30.0) -> WslCommandResult:
        return self.run(["--terminate", distro], timeout=timeout)

    def unregister(self, distro: str, *, timeout: float = 60.0) -> WslCommandResult:
        return self.run(["--unregister", distro], timeout=timeout)


__all__ = [
    "WslCommandResult",
    "WslDistroInfo",
    "WslRunner",
    "WslStatusInfo",
    "WslVersionInfo",
    "decode_wsl_output",
    "is_wsl_version_supported",
    "parse_version_tuple",
    "parse_wsl_list",
    "parse_wsl_status",
    "parse_wsl_version",
    "read_wsl_networking_mode",
    "wsl_environment",
]
