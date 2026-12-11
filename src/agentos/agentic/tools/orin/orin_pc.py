"""Read-only Orin PC Observer tools (methods of AgentToolset, W4 split)."""
from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from agentos.agentic.git_exclude import ensure_orin_excluded
from agentos.agentic.provider_content import image_block
from agentos.agentic.tools._shared import AgentToolError, ToolOutcome, _TEXT, _schema
from agentos.agentic.tools.spec import ToolSpec
from agentos.agentic.workspace import UPLOAD_DIRECTORY

if TYPE_CHECKING:
    from agentos.orin_pc.client import OrinPcClient

logger = logging.getLogger(__name__)

_PC_OFFLINE_MESSAGE = (
    "O Orin PC está desligado ou indisponível no momento. "
    "Peça ao usuário para ligar o Orin PC no painel do Orin antes de tentar novamente."
)
_PC_PAUSED_MESSAGE = (
    "O usuário pausou o compartilhamento do Orin PC com o Orin: você não pode ver a tela nem ler nada do PC agora. "
    "Responda com o que já sabe ou peça ao usuário para reativar \"O Orin vê a tela\" no painel do Orin PC."
)


class OrinPcTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def _orin_pc_client_instance(self) -> OrinPcClient:
        if not getattr(self, "_orin_pc_enabled", False):
            raise AgentToolError("As ferramentas do Orin PC só estão disponíveis em conversas vinculadas ao Orin PC.")
        client = getattr(self, "_orin_pc_client", None)
        if client is None:
            from agentos.orin_pc.client import OrinPcClient

            client = OrinPcClient()
            self._orin_pc_client = client
        return client

    def _require_orin_pc_running(self) -> OrinPcClient:
        client = self._orin_pc_client_instance()
        try:
            running = bool(client.is_running())
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(_PC_OFFLINE_MESSAGE) from exc
        if not running:
            raise AgentToolError(_PC_OFFLINE_MESSAGE)
        # The person's pause covers every read, not only the per-message capture; fail closed when unknown.
        try:
            sharing = bool(getattr(client.settings(), "context_sharing", False))
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(_PC_PAUSED_MESSAGE) from exc
        if not sharing:
            raise AgentToolError(_PC_PAUSED_MESSAGE)
        return client

    def _emit_orin_pc_capture_event(self, payload: Mapping[str, object]) -> None:
        cb = getattr(self, "_on_orin_pc_capture", None)
        if callable(cb):
            try:
                cb(dict(payload))
            except Exception:  # noqa: BLE001
                logger.debug("orin_pc capture callback failed", exc_info=True)

    def _save_orin_pc_screenshot_file(self, jpeg_bytes: bytes) -> tuple[str, str]:
        from agentos.orin_pc.capture import purge_expired_orin_pc_screenshots

        directory = self.workspace.root / UPLOAD_DIRECTORY
        directory.mkdir(parents=True, exist_ok=True)
        ensure_orin_excluded(self.workspace.root)
        purge_expired_orin_pc_screenshots(self.workspace.root)
        stamp = datetime.now(UTC).strftime("%H%M%S")
        filename = f"orin-pc-tela-{stamp}-{uuid4().hex[:6]}.jpg"
        target = directory / filename
        target.write_bytes(jpeg_bytes)
        rel_path = f"{UPLOAD_DIRECTORY}/{filename}"
        abs_path = target.resolve().as_posix()
        return rel_path, abs_path

    def orin_pc_screenshot(self) -> ToolOutcome:
        from agentos.orin_pc.capture import (
            MAX_SCREENSHOT_DIMENSION,
            SCREENSHOT_JPEG_QUALITY,
            normalize_screenshot_jpeg,
            wrap_untrusted_tool_output,
        )
        from agentos.orin_pc.models import OrinPcError

        client = self._require_orin_pc_running()
        try:
            shot = client.screenshot(fmt="jpeg", quality=SCREENSHOT_JPEG_QUALITY)
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível capturar a tela do Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível capturar a tela do Orin PC: {exc}") from exc

        data_b64 = shot.get("data_b64") if isinstance(shot, Mapping) else None
        if not isinstance(data_b64, str) or not data_b64.strip():
            raise AgentToolError("O Orin PC retornou uma captura de tela vazia.")
        try:
            raw = base64.b64decode(data_b64, validate=False)
            jpeg_bytes, width, height = normalize_screenshot_jpeg(
                raw,
                max_side=MAX_SCREENSHOT_DIMENSION,
                quality=SCREENSHOT_JPEG_QUALITY,
            )
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Falha ao processar a imagem capturada do Orin PC: {exc}") from exc

        rel_path, abs_path = self._save_orin_pc_screenshot_file(jpeg_bytes)
        geometry = f"{width}x{height}"
        self._emit_orin_pc_capture_event({
            "source": "tool",
            "active_window": "",
            "geometry": geometry,
        })

        content = wrap_untrusted_tool_output(
            f"Captura de tela atual do Orin PC ({geometry}) anexada abaixo.\n"
            f"Arquivo salvo em: {abs_path}\n"
            "Se a imagem não aparecer, leia este arquivo com a sua ferramenta nativa de leitura (read_file) "
            "passando esse caminho absoluto."
        )
        encoded = base64.b64encode(jpeg_bytes).decode("ascii")
        return ToolOutcome(
            "succeeded",
            f"Tela do Orin PC capturada ({geometry})",
            content,
            {
                "tool_kind": "orin_pc",
                "path": rel_path,
                "absolute_path": abs_path,
                "geometry": geometry,
                "media_type": "image/jpeg",
                "untrusted_external": True,
            },
            images=[image_block("image/jpeg", encoded)],
        )

    def orin_pc_context(self) -> ToolOutcome:
        from agentos.orin_pc.capture import format_context_block, parse_context_metadata
        from agentos.orin_pc.models import OrinPcError

        client = self._require_orin_pc_running()
        try:
            snap = client.snapshot()
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível ler o contexto do Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível ler o contexto do Orin PC: {exc}") from exc

        if not isinstance(snap, Mapping):
            raise AgentToolError("Resposta de snapshot inválida do Orin PC.")
        formatted = format_context_block(snap)
        active_window, geometry = parse_context_metadata(formatted)
        self._emit_orin_pc_capture_event({
            "source": "tool",
            "active_window": active_window,
            "geometry": geometry,
        })
        return ToolOutcome(
            "succeeded",
            f"Contexto do Orin PC capturado ({active_window or 'sem janela ativa'})"[:240],
            formatted,
            {
                "tool_kind": "orin_pc",
                "active_window": active_window,
                "geometry": geometry,
                "untrusted_external": True,
            },
        )

    def orin_pc_read_file(
        self,
        path: str,
        offset: int = 1,
        limit: int = 400,
    ) -> ToolOutcome:
        from agentos.orin_pc.capture import wrap_untrusted_tool_output
        from agentos.orin_pc.models import OrinPcError

        clean_path = str(path or "").strip()
        if not clean_path:
            raise AgentToolError("Informe o caminho do arquivo no Orin PC (path).")
        safe_offset = max(1, int(offset or 1))
        safe_limit = max(1, min(int(limit or 400), 2000))
        client = self._require_orin_pc_running()
        try:
            res = client.read_file(clean_path, offset=safe_offset, limit=safe_limit)
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível ler '{clean_path}' no Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível ler '{clean_path}' no Orin PC: {exc}") from exc

        real_path = str(res.get("path") or clean_path)
        raw_text = str(res.get("text") or "")
        start_line = int(res.get("start_line") or safe_offset)
        end_line = int(res.get("end_line") or start_line)
        total_lines = int(res.get("total_lines") or end_line)
        truncated = bool(res.get("truncated"))

        numbered_lines = [
            f"{start_line + idx}: {line}"
            for idx, line in enumerate(raw_text.splitlines())
        ]
        header = f"Arquivo: {real_path} (linhas {start_line}-{end_line} de {total_lines})"
        if truncated:
            header += " [truncado]"
        body = header + ("\n" + "\n".join(numbered_lines) if numbered_lines else "\n(arquivo vazio)")
        return ToolOutcome(
            "succeeded",
            f"Leu {real_path} no Orin PC"[:240],
            wrap_untrusted_tool_output(body),
            {
                "tool_kind": "orin_pc",
                "path": real_path,
                "start_line": start_line,
                "end_line": end_line,
                "total_lines": total_lines,
                "truncated": truncated,
                "untrusted_external": True,
            },
        )

    def orin_pc_list_dir(self, path: str) -> ToolOutcome:
        from agentos.orin_pc.capture import wrap_untrusted_tool_output
        from agentos.orin_pc.models import OrinPcError

        clean_path = str(path or "").strip()
        if not clean_path:
            raise AgentToolError("Informe o caminho do diretório no Orin PC (path).")
        client = self._require_orin_pc_running()
        try:
            res = client.list_dir(clean_path)
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível listar '{clean_path}' no Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível listar '{clean_path}' no Orin PC: {exc}") from exc

        real_path = str(res.get("path") or clean_path)
        raw_entries = res.get("entries")
        entries: list[str] = []
        if isinstance(raw_entries, Sequence) and not isinstance(raw_entries, (str, bytes)):
            for item in raw_entries:
                if not isinstance(item, Mapping):
                    continue
                name = str(item.get("name") or "")
                kind = str(item.get("type") or "other")
                size = item.get("size")
                size_part = f" ({size} B)" if isinstance(size, int) and kind == "file" else ""
                entries.append(f"[{kind}] {name}{size_part}")
        truncated = bool(res.get("truncated"))
        header = f"Diretório: {real_path} ({len(entries)} entradas)"
        if truncated:
            header += " [truncado]"
        body = header + ("\n" + "\n".join(entries) if entries else "\n(vazio)")
        return ToolOutcome(
            "succeeded",
            f"Listou {real_path} no Orin PC ({len(entries)} itens)"[:240],
            wrap_untrusted_tool_output(body),
            {
                "tool_kind": "orin_pc",
                "path": real_path,
                "count": len(entries),
                "truncated": truncated,
                "untrusted_external": True,
            },
        )

    def orin_pc_terminal_output(self, lines: int = 80) -> ToolOutcome:
        from agentos.orin_pc.capture import wrap_untrusted_tool_output
        from agentos.orin_pc.models import OrinPcError

        safe_lines = max(1, min(int(lines or 80), 500))
        client = self._require_orin_pc_running()
        try:
            res = client.terminal_tail(lines=safe_lines)
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível ler o terminal do Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível ler o terminal do Orin PC: {exc}") from exc

        log_path = res.get("log")
        text = str(res.get("text") or "").strip()
        updated_at = res.get("updated_at")
        if not text:
            body = "Nenhuma saída recente de terminal registrada no Orin PC."
        else:
            meta_parts: list[str] = []
            if log_path:
                meta_parts.append(f"log: {log_path}")
            if updated_at:
                meta_parts.append(f"atualizado em: {updated_at}")
            meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
            body = f"Últimas linhas do terminal do Orin PC{meta}:\n{text}"
        return ToolOutcome(
            "succeeded",
            "Leu saída recente do terminal do Orin PC",
            wrap_untrusted_tool_output(body),
            {
                "tool_kind": "orin_pc",
                "log": str(log_path) if log_path else None,
                "updated_at": str(updated_at) if updated_at else None,
                "untrusted_external": True,
            },
        )

    def orin_pc_browser_page(self, mode: str = "summary") -> ToolOutcome:
        from agentos.orin_pc.capture import wrap_untrusted_tool_output
        from agentos.orin_pc.models import OrinPcError

        clean_mode = str(mode or "summary").strip().lower()
        if clean_mode not in {"summary", "text", "selection"}:
            raise AgentToolError("Parâmetro 'mode' inválido. Use 'summary', 'text' ou 'selection'.")
        client = self._require_orin_pc_running()
        try:
            res = client.browser_page(mode=clean_mode)
        except OrinPcError as exc:
            raise AgentToolError(f"Não foi possível ler a página do navegador no Orin PC: {exc.message}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"Não foi possível ler a página do navegador no Orin PC: {exc}") from exc

        url = str(res.get("url") or "").strip()
        title = str(res.get("title") or "").strip()
        selection = str(res.get("selection") or "").strip()
        text = str(res.get("text") or "").strip()
        parts: list[str] = []
        if title:
            parts.append(f"Título: {title}")
        if url:
            parts.append(f"URL: {url}")
        if selection:
            parts.append(f"Seleção:\n{selection}")
        if text:
            parts.append(f"Texto:\n{text}")
        body = "\n".join(parts) if parts else "A aba ativa do navegador no Orin PC está vazia."
        return ToolOutcome(
            "succeeded",
            f"Leu página do navegador no Orin PC ({title or url or 'aba ativa'})"[:240],
            wrap_untrusted_tool_output(body),
            {
                "tool_kind": "orin_pc",
                "url": url,
                "title": title,
                "mode": clean_mode,
                "untrusted_external": True,
            },
        )


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="orin_pc_screenshot",
        description=(
            "Capture a fresh JPEG screenshot of the user's Orin PC Linux desktop (Observer mode, read-only). "
            "Returns the image block and the absolute path of the saved JPEG in .orin/uploads/."
        ),
        legacy_schema=_schema({}),
        handler="orin_pc_screenshot",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=750,
    ),
    ToolSpec(
        key="orin_pc_context",
        description=(
            "Read a fresh structured snapshot of the user's Orin PC desktop (active window, open windows, "
            "X11 selection, VS Code editor state, recent terminal output, and active browser tab). Read-only."
        ),
        legacy_schema=_schema({}),
        handler="orin_pc_context",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=751,
    ),
    ToolSpec(
        key="orin_pc_read_file",
        description=(
            "Read a text file inside the user's Orin PC Linux environment with line numbers (read-only). "
            "Sensitive paths such as ~/.ssh, ~/.gnupg, keyrings, and browser profiles are denied."
        ),
        legacy_schema=_schema(
            {
                "path": {**_TEXT, "description": "Absolute or home-relative Linux path on the Orin PC."},
                "offset": {"type": "integer", "minimum": 1, "description": "1-based starting line number (default 1)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 2000, "description": "Maximum number of lines to read (default 400)."},
            },
            ("path",),
        ),
        handler="orin_pc_read_file",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=752,
    ),
    ToolSpec(
        key="orin_pc_list_dir",
        description="List entries in a directory inside the user's Orin PC Linux environment (read-only).",
        legacy_schema=_schema(
            {
                "path": {**_TEXT, "description": "Directory path on the Orin PC."},
            },
            ("path",),
        ),
        handler="orin_pc_list_dir",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=753,
    ),
    ToolSpec(
        key="orin_pc_terminal_output",
        description="Read the most recent lines from the user's Orin PC terminal log (ANSI stripped, read-only).",
        legacy_schema=_schema(
            {
                "lines": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Number of trailing lines to read (default 80)."},
            }
        ),
        handler="orin_pc_terminal_output",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=754,
    ),
    ToolSpec(
        key="orin_pc_browser_page",
        description="Read the active Chromium tab on the user's Orin PC (URL, title, selection, and visible text; read-only).",
        legacy_schema=_schema(
            {
                "mode": {
                    "type": "string",
                    "enum": ["summary", "text", "selection"],
                    "description": "Extraction mode: 'summary' (default), 'text', or 'selection'.",
                },
            }
        ),
        handler="orin_pc_browser_page",
        kind="orin_pc",
        read_only=True,
        available=lambda self: bool(getattr(self, "_orin_pc_enabled", False)),
        order=755,
    ),
)

__all__ = ["OrinPcTools", "SPECS"]
