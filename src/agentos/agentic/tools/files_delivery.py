"""Workspace file delivery tool (`send_file`) and safe opaque archive inspection (R-69).

Validates paths inside the conversation workspace, streams headers/chunks without loading
large files into memory, keeps ``uploads/media.py`` allowlist untouched, inspects ``.zip``
archives without extracting (blocking path traversal and zip bombs), and returns a
``workspace_file`` payload consumed directly by ``WorkspaceFileCard`` in the chat timeline.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.tools._shared import AgentToolError, _schema
from agentos.agentic.tools.spec import ToolInput, ToolSpec
from agentos.uploads.media import UploadRejected, classify

OPAQUE_DELIVERY_EXTENSIONS: frozenset[str] = frozenset(
    {".zip", ".svg", ".sqlite", ".db", ".parquet", ".har"}
)

MAX_DELIVERY_FILE_BYTES = 250 * 1024 * 1024  # 250 MiB
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_DEPTH = 16
MAX_ZIP_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MiB
MAX_ZIP_COMPRESSION_RATIO = 100.0
_HEADER_SAMPLE_BYTES = 65_536


def inspect_zip_safely(
    path: Path,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_depth: int = MAX_ZIP_DEPTH,
    max_uncompressed_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> dict[str, Any]:
    """Inspect a ``.zip`` archive without extracting it, rejecting traversal and zip bombs."""
    try:
        zf = zipfile.ZipFile(path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise AgentToolError(f"Arquivo .zip inválido ou corrompido: {exc}") from None

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise AgentToolError(
                f"Arquivo .zip excede o limite de {max_entries} entradas ({len(infos)})."
            )
        total_uncompressed = 0
        total_compressed = 0
        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if raw_name.startswith("/") or (len(raw_name) >= 2 and raw_name[1] == ":"):
                raise AgentToolError(f"Entrada insegura (caminho absoluto) no .zip: {info.filename}")
            parts = PurePosixPath(raw_name).parts
            if any(part == ".." for part in parts):
                raise AgentToolError(f"Entrada insegura (path traversal) no .zip: {info.filename}")
            if len(parts) > max_depth:
                raise AgentToolError(f"Profundidade de diretórios no .zip excede o limite de {max_depth}.")
            uncompressed = max(0, int(info.file_size))
            compressed = max(0, int(info.compress_size))
            total_uncompressed += uncompressed
            total_compressed += compressed
            if total_uncompressed > max_uncompressed_bytes:
                raise AgentToolError("Arquivo .zip excede o limite de tamanho descomprimido (anti-zip-bomb).")
            if uncompressed >= 1_048_576:
                ratio = uncompressed / max(1, compressed)
                if ratio > max_ratio:
                    raise AgentToolError(
                        f"Taxa de compressão suspeita no .zip ({ratio:.1f}x > {max_ratio:.0f}x; anti-zip-bomb)."
                    )
        if total_uncompressed >= 1_048_576:
            overall_ratio = total_uncompressed / max(1, total_compressed)
            if overall_ratio > max_ratio:
                raise AgentToolError(
                    f"Taxa de compressão total suspeita no .zip ({overall_ratio:.1f}x; anti-zip-bomb)."
                )
        return {
            "entries": len(infos),
            "uncompressed_bytes": total_uncompressed,
            "compressed_bytes": total_compressed,
        }


def _read_sample_streaming(path: Path, max_bytes: int = _HEADER_SAMPLE_BYTES) -> bytes:
    chunks: list[bytes] = []
    remaining = max_bytes
    with path.open("rb") as handle:
        while remaining > 0:
            chunk = handle.read(min(16_384, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    return b"".join(chunks)


def _validate_opaque_magic(path: Path, ext: str, head: bytes) -> dict[str, Any]:
    if ext == ".zip":
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            raise AgentToolError("Assinatura mágica inválida para arquivo .zip.")
        return {"zip_summary": inspect_zip_safely(path)}
    if ext in {".sqlite", ".db"}:
        if not head.startswith(b"SQLite format 3\x00"):
            raise AgentToolError(f"Assinatura mágica inválida para banco SQLite ({ext}).")
        return {}
    if ext == ".parquet":
        if not head.startswith(b"PAR1"):
            raise AgentToolError("Assinatura mágica inválida para arquivo .parquet.")
        return {}
    if ext == ".svg":
        text_head = head.decode("utf-8", errors="ignore").lower()
        if "<svg" not in text_head:
            raise AgentToolError("Arquivo .svg não contém elemento <svg> válido.")
        return {}
    if ext == ".har":
        try:
            with path.open("r", encoding="utf-8") as handle:
                parsed = json.load(handle)
        except Exception as exc:
            raise AgentToolError(f"Arquivo .har não é JSON válido: {exc}") from None
        if not isinstance(parsed, dict) or "log" not in parsed:
            raise AgentToolError("Arquivo .har inválido: objeto 'log' ausente.")
        return {}
    return {}


def classify_delivery_file(path: Path) -> dict[str, Any]:
    """Classify a workspace file for user delivery without relaxing ``uploads/media.py``."""
    if not path.is_file():
        raise AgentToolError(f"Arquivo não encontrado: {path.name}")
    size = path.stat().st_size
    if size > MAX_DELIVERY_FILE_BYTES:
        raise AgentToolError("Arquivo excede o tamanho máximo permitido para entrega (250 MB).")

    ext = path.suffix.lower()
    head = _read_sample_streaming(path)

    if ext in OPAQUE_DELIVERY_EXTENSIONS:
        extra = _validate_opaque_magic(path, ext, head)
        return {
            "mime": "application/octet-stream",
            "kind": "opaque",
            "opaque": True,
            "size": size,
            **extra,
        }

    try:
        media_type, kind = classify(path.name, head)
        return {
            "mime": media_type,
            "kind": kind,
            "opaque": False,
            "size": size,
        }
    except UploadRejected:
        return {
            "mime": "application/octet-stream",
            "kind": "opaque",
            "opaque": True,
            "size": size,
        }


class FilesDeliveryTools:
    """Mixin on ``AgentToolset`` exposing ``send_file``."""

    def send_file(self, path: str, label: str | None = None) -> dict[str, Any]:
        raw_path = str(path or "").strip()
        if not raw_path:
            raise AgentToolError("path é obrigatório para enviar um arquivo.")
        try:
            target = self.workspace.resolve(raw_path)
        except Exception as exc:
            raise AgentToolError(f"Caminho fora do workspace da conversa: {exc}") from None
        if not target.is_file():
            raise AgentToolError(f"Arquivo não encontrado no workspace: {raw_path}")

        info = classify_delivery_file(target)
        rel_path = target.relative_to(self.workspace.root).as_posix()
        encoded_rel_path = quote(rel_path, safe="/")
        conv_id = str(getattr(self, "conversation_id", "") or "").strip()
        download_url = (
            f"/v1/conversations/{quote(conv_id, safe='')}/files/{encoded_rel_path}?disposition=attachment"
            if conv_id
            else f"/v1/files/download?path={quote(rel_path, safe='')}"
        )
        display_name = str(label or "").strip() or target.name
        workspace_file = {
            "path": rel_path,
            "name": display_name,
            "mime": info["mime"],
            "size": int(info["size"]),
            "opaque": bool(info["opaque"]),
            "download_url": download_url,
        }
        return {
            "summary": f"Enviou arquivo {display_name}"[:240],
            "content": (
                f"Arquivo `{rel_path}` pronto para download ({info['size']} bytes, "
                f"mime={info['mime']}, opaque={info['opaque']})."
            ),
            "payload": {
                "path": rel_path,
                "workspace_file": workspace_file,
            },
            "tool_output": workspace_file,
        }


class SendFileArgs(ToolInput):
    model_config = ConfigDict(extra="ignore")
    path: str = Field(min_length=1, max_length=1024, description="Relative path to a file inside the conversation workspace.")
    label: str | None = Field(default=None, max_length=255, description="Optional display label for the delivered file card.")


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="send_file",
        description=(
            "Deliver an existing file from the conversation workspace to the user as a safe downloadable "
            "card in the chat timeline. Supports media, text/PDF, and inspected opaque archives (.zip, .svg, .sqlite, .db, .parquet, .har)."
        ),
        legacy_schema=_schema(
            {
                "path": {"type": "string", "description": "Relative path to a file inside the conversation workspace."},
                "label": {"type": "string", "description": "Optional display label for the delivered file card."},
            },
            ("path",),
        ),
        handler="send_file",
        kind="files",
        policy_tags=("read_only",),
        input_model=SendFileArgs,
        order=145,
    ),
)

__all__ = [
    "FilesDeliveryTools",
    "OPAQUE_DELIVERY_EXTENSIONS",
    "SPECS",
    "classify_delivery_file",
    "inspect_zip_safely",
]
