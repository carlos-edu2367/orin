"""Tests for Etapa 3.11 (R-69): safe file download contract, send_file tool, and safe zip inspection."""
from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
from agentos.agentic.tools.files_delivery import classify_delivery_file, inspect_zip_safely
from agentos.agentic.tools.public_names import PUBLIC_NAMES
from agentos.agentic.tools._shared import AgentToolError
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api.file_download import (
    INLINE_SAFE_MEDIA_TYPES,
    download_headers,
    resolve_safe_download,
)
from agentos.uploads.media import UploadRejected, classify


def test_safe_download_blocks_svg_html_js_xml_inline_and_allows_audio_video_inline() -> None:
    # Active/scriptable formats MUST be forced to attachment + application/octet-stream
    for fname, mime in [
        ("diagram.svg", "image/svg+xml"),
        ("page.html", "text/html"),
        ("script.js", "application/javascript"),
        ("feed.xml", "application/xml"),
    ]:
        eff_mime, eff_disp, headers = resolve_safe_download(fname, mime, disposition="inline")
        assert eff_disp == "attachment"
        assert eff_mime == "application/octet-stream"
        assert headers["Content-Disposition"].startswith("attachment;")
        assert "filename*=UTF-8''" in headers["Content-Disposition"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "private, no-store"

    # Safe audio, video, image, and PDF remain inline when requested
    for fname, mime in [
        ("clip.mp3", "audio/mpeg"),
        ("demo.mp4", "video/mp4"),
        ("voice.wav", "audio/wav"),
        ("movie.webm", "video/webm"),
        ("photo.png", "image/png"),
        ("doc.pdf", "application/pdf"),
    ]:
        assert mime in INLINE_SAFE_MEDIA_TYPES
        eff_mime, eff_disp, headers = resolve_safe_download(fname, mime, disposition="inline")
        assert eff_disp == "inline"
        assert eff_mime == mime
        assert headers["Content-Disposition"].startswith("inline;")
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "private, no-store"

    # Non-ASCII filename encodes cleanly via RFC 5987
    h = download_headers("relatório final.pdf", "application/pdf", "attachment")
    assert "filename*=UTF-8''relat%C3%B3rio%20final.pdf" in h["Content-Disposition"]


def test_send_file_registered_and_delivers_opaque_formats_without_relaxing_uploads_allowlist(tmp_path: Path) -> None:
    assert "send_file" in CODE_MODE_CORE_TOOLS
    assert PUBLIC_NAMES.get("send_file") == "SendFile"

    ws = ConversationWorkspace(tmp_path, "conv-deliv")
    # 1. Valid zip
    zip_path = ws.root / "bundle.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("src/app.py", "print('ok')\n")

    # 2. Valid svg
    svg_path = ws.root / "logo.svg"
    svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>', encoding="utf-8")

    # 3. Valid sqlite
    db_path = ws.root / "data.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()

    # 4. Valid parquet magic
    pq_path = ws.root / "metrics.parquet"
    pq_path.write_bytes(b"PAR1" + b"\x00" * 32 + b"PAR1")

    # 5. Valid har
    har_path = ws.root / "trace.har"
    har_path.write_text(json.dumps({"log": {"version": "1.2", "entries": []}}), encoding="utf-8")

    # Verify uploads/media.py allowlist was NOT relaxed for .zip/.sqlite/.parquet
    with pytest.raises(UploadRejected):
        classify("bundle.zip", zip_path.read_bytes())
    with pytest.raises(UploadRejected):
        classify("data.sqlite", db_path.read_bytes())
    with pytest.raises(UploadRejected):
        classify("metrics.parquet", pq_path.read_bytes())

    toolset = AgentToolset(ws, code_mode_active=True, conversation_id="conv-deliv")
    for name in ("bundle.zip", "logo.svg", "data.sqlite", "metrics.parquet", "trace.har"):
        outcome = toolset.invoke("send_file", {"path": name})
        assert outcome.status == "succeeded", f"{name}: {outcome.content}"
        wf = outcome.payload["workspace_file"]
        assert outcome.data["tool_output"] == wf
        assert wf["path"] == name
        assert wf["mime"] == "application/octet-stream"
        assert wf["opaque"] is True
        assert wf["download_url"] == f"/v1/conversations/conv-deliv/files/{name}?disposition=attachment"


def test_zip_inspection_rejects_path_traversal_and_zip_bomb(tmp_path: Path) -> None:
    traversal_zip = tmp_path / "traversal.zip"
    with zipfile.ZipFile(traversal_zip, "w") as zf:
        zf.writestr("../escape.txt", "evil")
    with pytest.raises(AgentToolError, match="path traversal"):
        inspect_zip_safely(traversal_zip)

    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", b"\x00" * (2 * 1024 * 1024))
    with pytest.raises(AgentToolError, match="anti-zip-bomb"):
        inspect_zip_safely(bomb_zip)

    # Also verify classify_delivery_file rejects a fake .zip with wrong magic bytes
    fake_zip = tmp_path / "fake.zip"
    fake_zip.write_bytes(b"NOT_A_ZIP_FILE")
    with pytest.raises(AgentToolError, match="Assinatura mágica inválida"):
        classify_delivery_file(fake_zip)
