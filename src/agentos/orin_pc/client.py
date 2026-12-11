"""Stateless cross-process client for Orin PC (usable from API and chat worker processes)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentos.installation import orin_paths

from .models import (
    AGENT_BIN,
    DEFAULT_AGENT_TIMEOUT,
    DEFAULT_DISTRO,
    LINUX_USER,
    OrinPcAgentError,
    OrinPcWslError,
    PcSettings,
    PcState,
)
from .settings import OrinPcSettingsStore, OrinPcStateStore
from .wsl import WslRunner


class OrinPcClient:
    """Stateless client that reads persisted Orin PC state/settings and runs one-shot agent calls.

    Designed to work in any process (including the chat worker, which runs outside the API process
    in the desktop app) without sharing in-memory manager state.
    """

    def __init__(
        self,
        distro: str = DEFAULT_DISTRO,
        data_dir: str | Path | None = None,
        *,
        runner: WslRunner | None = None,
    ) -> None:
        self._distro = distro
        self._data_dir = Path(data_dir) if data_dir is not None else orin_paths().data / "orin-pc"
        self._runner = runner if runner is not None else WslRunner()
        self._state_store = OrinPcStateStore(self._data_dir / "state.json")
        self._settings_store = OrinPcSettingsStore(self._data_dir / "settings.json")

    @property
    def distro(self) -> str:
        return self._distro

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def state(self) -> dict[str, Any] | None:
        """Read the latest persisted ``state.json`` written by ``OrinPcManager``."""
        return self._state_store.load()

    def settings(self) -> PcSettings:
        """Read ``settings.json`` (returning defaults if missing)."""
        return self._settings_store.load()

    def _is_distro_running(self, *, timeout: float = 10.0) -> bool:
        """Check ``wsl -l -v`` without ever booting a stopped distro."""
        entry = self._runner.find_distro(self._distro, timeout=timeout)
        return entry is not None and entry.state.lower() == "running"

    def is_running(self) -> bool:
        """Return True only when persisted state is ``running`` AND the WSL distro is ``Running``."""
        current = self.state()
        if current is None or current.get("state") != PcState.RUNNING.value:
            return False
        try:
            return self._is_distro_running()
        except OrinPcWslError:
            return False

    def call(
        self,
        op: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> dict[str, Any]:
        """Execute one-shot ``orin-pc-agent call <op>`` passing args as JSON on stdin.

        Refuses with ``not_running`` if the distro is not currently ``Running`` in WSL so a
        read-only tool call can never boot a stopped distro as a side effect.
        """
        if not isinstance(op, str) or not op.strip():
            raise OrinPcAgentError("invalid_usage", "Operação do agente inválida.", status_code=400)
        try:
            if not self._is_distro_running(timeout=min(10.0, float(timeout))):
                raise OrinPcAgentError(
                    "not_running",
                    "O Orin PC está desligado.",
                    status_code=409,
                )
        except OrinPcWslError as exc:
            raise OrinPcAgentError(exc.code, exc.message, status_code=exc.status_code) from exc

        payload = json.dumps(args if args is not None else {}, separators=(",", ":")).encode("utf-8")
        try:
            res = self._runner.run(
                ["-d", self._distro, "-u", LINUX_USER, "--exec", "/usr/bin/python3", AGENT_BIN, "call", op.strip()],
                input=payload,
                timeout=timeout,
            )
        except OrinPcWslError as exc:
            raise OrinPcAgentError(exc.code, exc.message, status_code=exc.status_code) from exc

        if res.returncode == 2:
            detail = (res.stderr or res.stdout).strip() or f"Erro de uso ao invocar '{op}'."
            raise OrinPcAgentError("invalid_usage", detail, status_code=400)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip() or f"Falha ao executar '{op}' (exit {res.returncode})."
            raise OrinPcAgentError("agent_failed", detail, status_code=502)

        parsed = self._parse_response(res.stdout)
        if parsed.get("ok") is True:
            result = parsed.get("result")
            return result if isinstance(result, dict) else {"value": result}
        err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
        code = str(err.get("code") or "agent_error")
        message = str(err.get("message") or "Erro retornado pelo agente do Orin PC.")
        raise OrinPcAgentError(code, message)

    # Convenience typed wrappers

    def hello(self, *, timeout: float = DEFAULT_AGENT_TIMEOUT) -> dict[str, Any]:
        return self.call("hello", {}, timeout=timeout)

    def session_status(self, *, timeout: float = DEFAULT_AGENT_TIMEOUT) -> dict[str, Any]:
        return self.call("session_status", {}, timeout=timeout)

    def snapshot(self, *, max_chars: int = 6000, timeout: float = DEFAULT_AGENT_TIMEOUT) -> dict[str, Any]:
        return self.call("snapshot", {"max_chars": int(max_chars)}, timeout=timeout)

    def screenshot(
        self,
        *,
        fmt: str = "jpeg",
        quality: int = 80,
        timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> dict[str, Any]:
        return self.call("screenshot", {"format": fmt, "quality": int(quality)}, timeout=timeout)

    def read_file(
        self,
        path: str,
        *,
        offset: int = 1,
        limit: int = 400,
        max_bytes: int = 200_000,
        timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> dict[str, Any]:
        return self.call(
            "read_file",
            {"path": path, "offset": int(offset), "limit": int(limit), "max_bytes": int(max_bytes)},
            timeout=timeout,
        )

    def list_dir(
        self,
        path: str,
        *,
        max_entries: int = 200,
        timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> dict[str, Any]:
        return self.call("list_dir", {"path": path, "max_entries": int(max_entries)}, timeout=timeout)

    def terminal_tail(self, *, lines: int = 80, timeout: float = DEFAULT_AGENT_TIMEOUT) -> dict[str, Any]:
        return self.call("terminal_tail", {"lines": int(lines)}, timeout=timeout)

    def browser_page(
        self,
        *,
        mode: str = "summary",
        max_chars: int = 8000,
        timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> dict[str, Any]:
        return self.call("browser_page", {"mode": mode, "max_chars": int(max_chars)}, timeout=timeout)

    def health(self, *, timeout: float = DEFAULT_AGENT_TIMEOUT) -> dict[str, Any]:
        return self.call("health", {}, timeout=timeout)

    @staticmethod
    def _parse_response(stdout: str) -> dict[str, Any]:
        raw = stdout.strip()
        if not raw:
            raise OrinPcAgentError("invalid_response", "O agente do Orin PC não retornou resposta.", status_code=502)
        # Prefer full stdout; fall back to the last non-empty JSON line if anything preceded it.
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
            for line in reversed(raw.splitlines()):
                candidate = line.strip()
                if not candidate:
                    continue
                try:
                    data = json.loads(candidate)
                    break
                except json.JSONDecodeError:
                    continue
        if not isinstance(data, dict) or "ok" not in data:
            raise OrinPcAgentError("invalid_response", "Resposta JSON inválida do agente do Orin PC.", status_code=502)
        return data


__all__ = ["OrinPcClient"]
