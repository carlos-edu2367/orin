"""Integration tests for /v1/themes and /v1/theme-presets HTTP routes."""

from __future__ import annotations

import io
import json
import re
import stat
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from PIL import Image

from agentos.events.signal_bus import ActivitySignalBus, set_activity_signal_bus
from agentos.installation import reset_cached_paths
from agentos.themes.presets import PresetStore
from agentos.themes.state import ThemeStateRepository
from agentos.themes.store import user_themes_root
from tests.integration.server_world import Session, build_server_world

THEME_CLIENT_HEADER = {"X-Orin-Theme-Client": "1"}


def _make_theme(
    name: str = "Neon Tokyo",
    accent: str = "#7c5cff",
    **extra: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schemaVersion": 1,
        "name": name,
        "author": "Carlos",
        "description": "Custom theme for integration test",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#101218",
                    "surface": "#1a1d26",
                    "text": "#f0f2f8",
                    "accent": accent,
                }
            }
        },
    }
    data.update(extra)
    return data


def _make_png_bytes(width: int = 16, height: int = 16, color: tuple[int, int, int, int] = (40, 120, 220, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _theme_headers(session: Session, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {**session.headers(), **THEME_CLIENT_HEADER}
    if extra:
        headers.update(extra)
    return headers


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw.split("\n\n"):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        frame: dict[str, Any] = {}
        data_parts: list[str] = []
        for line in lines:
            if line.startswith("id:"):
                frame["id"] = line[3:].strip()
            elif line.startswith("event:"):
                frame["event"] = line[6:].strip()
            elif line.startswith("data:"):
                data_parts.append(line[5:].strip())
        if data_parts:
            frame["data"] = json.loads("\n".join(data_parts))
        if frame:
            frames.append(frame)
    return frames


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    w = build_server_world(tmp_path, monkeypatch)
    yield w
    reset_cached_paths()


def _assert_no_disk_path_or_stack(text: str, home: Path) -> None:
    assert str(home) not in text
    assert str(home).replace("\\", "/") not in text
    assert "Traceback" not in text
    assert "File \"" not in text


def test_missing_theme_client_header_returns_403_before_reading_body(world) -> None:
    a = world.admin()
    # Create one theme validly so we can test all mutation endpoints without header.
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Base")},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    etag = created.json()["etag"]

    consumed_chunks = 0

    def _never_read_body():
        nonlocal consumed_chunks
        consumed_chunks += 1
        yield b'{"theme": {}}'

    # Streaming body without X-Orin-Theme-Client must be rejected BEFORE consuming body
    resp = a.api.post(
        "/v1/themes",
        content=_never_read_body(),
        headers={**a.headers(), "Content-Type": "application/json"},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "theme_client_header_required"
    assert consumed_chunks == 0

    # Wrong value also 403
    resp_wrong = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Wrong")},
        headers={**a.headers(), "X-Orin-Theme-Client": "0"},
    )
    assert resp_wrong.status_code == 403
    assert resp_wrong.json()["error"]["code"] == "theme_client_header_required"

    # Every other mutation endpoint rejects missing header with 403
    mutations = [
        ("PUT", "/v1/themes/active", {"refs": {"general": f"custom:{tid}"}}, {}),
        ("POST", "/v1/themes/import", None, {}),
        ("PUT", f"/v1/themes/{tid}", {"theme": _make_theme("Edited")}, {"If-Match": f'"{etag}"'}),
        ("DELETE", f"/v1/themes/{tid}", None, {}),
        ("POST", f"/v1/themes/{tid}/duplicate", {}, {}),
        ("POST", f"/v1/themes/{tid}/assets", None, {}),
        ("PUT", f"/v1/themes/{tid}/draft", {"theme": _make_theme("Draft")}, {"If-Match": f'"{etag}"'}),
        ("DELETE", f"/v1/themes/{tid}/draft", None, {}),
        ("POST", f"/v1/themes/{tid}/draft/publish", None, {"If-Match": f'"{etag}"'}),
        ("POST", "/v1/theme-presets/sample/duplicate", {}, {}),
    ]
    for method, path, payload, extra_hdr in mutations:
        r = a.api.request(
            method,
            path,
            json=payload if payload is not None else None,
            headers={**a.headers(), **extra_hdr},
        )
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "theme_client_header_required"


def test_user_a_b_isolation_across_all_routes(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)

    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Segredo A"), "css": "orin-button { color: #fff; }"},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    etag = created.json()["etag"]

    # Upload an asset and save a draft on A's theme
    png = _make_png_bytes()
    up = a.api.post(
        f"/v1/themes/{tid}/assets",
        content=png,
        headers=_theme_headers(a, {"Content-Type": "image/png"}),
    )
    assert up.status_code == 201, up.text
    asset_name = up.json()["name"]

    draft = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Rascunho Segredo A")},
        headers=_theme_headers(a, {"If-Match": f'"{etag}"'}),
    )
    assert draft.status_code == 200, draft.text
    draft_etag = draft.json()["etag"]

    # B listing sees nothing from A
    b_list = b.api.get("/v1/themes")
    assert b_list.status_code == 200
    assert b_list.json()["themes"] == []
    assert tid not in b_list.text
    assert "Segredo A" not in b_list.text

    # B receives 404 on every owned route targeting A's theme
    owned_calls = [
        ("GET", f"/v1/themes/{tid}", None, {}),
        ("PUT", f"/v1/themes/{tid}", {"theme": _make_theme("Hijack")}, {"If-Match": f'"{etag}"'}),
        ("DELETE", f"/v1/themes/{tid}", None, {}),
        ("POST", f"/v1/themes/{tid}/duplicate", {"name": "Clone"}, {}),
        ("POST", f"/v1/themes/{tid}/assets", None, {"Content-Type": "image/png"}),
        ("GET", f"/v1/themes/{tid}/assets/{asset_name}", None, {}),
        ("GET", f"/v1/themes/{tid}/export", None, {}),
        ("GET", f"/v1/themes/{tid}/draft", None, {}),
        ("PUT", f"/v1/themes/{tid}/draft", {"theme": _make_theme("Hijack Draft")}, {"If-Match": f'"{draft_etag}"'}),
        ("DELETE", f"/v1/themes/{tid}/draft", None, {}),
        ("POST", f"/v1/themes/{tid}/draft/publish", None, {"If-Match": f'"{draft_etag}"'}),
    ]
    for method, path, payload, extra_hdr in owned_calls:
        hdrs = _theme_headers(b, extra_hdr) if method != "GET" else extra_hdr
        if path.endswith("/assets") and method == "POST":
            resp = b.api.post(path, content=png, headers=hdrs)
        else:
            resp = b.api.request(method, path, json=payload, headers=hdrs)
        assert resp.status_code == 404, (method, path, resp.status_code, resp.text)
        assert resp.json()["error"]["code"] == "theme_not_found"
        assert "Segredo A" not in resp.text

    # B cannot activate A's theme via PUT /v1/themes/active (404 with path)
    act_b = b.api.put(
        "/v1/themes/active",
        json={"refs": {"chat": f"custom:{tid}"}},
        headers=_theme_headers(b),
    )
    assert act_b.status_code == 404, act_b.text
    err = act_b.json()["error"]
    assert err["code"] == "theme_not_found"
    assert any(p["path"] == "refs.chat" for p in err["problems"])

    # A's theme and draft remain untouched
    a_get = a.api.get(f"/v1/themes/{tid}")
    assert a_get.status_code == 200
    assert a_get.json()["etag"] == etag
    assert a_get.json()["draft"]["etag"] == draft_etag


def test_if_match_missing_and_stale_on_put_draft_and_publish(world) -> None:
    a = world.admin()
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("V1")},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201
    tid = created.json()["id"]
    etag_v1 = created.json()["etag"]
    assert created.headers.get("etag") == f'"{etag_v1}"'

    # 1. PUT /v1/themes/{id} without If-Match -> 428
    r_no_if = a.api.put(
        f"/v1/themes/{tid}",
        json={"theme": _make_theme("V2")},
        headers=_theme_headers(a),
    )
    assert r_no_if.status_code == 428, r_no_if.text
    assert r_no_if.json()["error"]["code"] == "theme_precondition_required"

    # 2. PUT /v1/themes/{id} with stale If-Match -> 409 with current ETag in body & header
    r_stale = a.api.put(
        f"/v1/themes/{tid}",
        json={"theme": _make_theme("V2")},
        headers=_theme_headers(a, {"If-Match": '"0000000000000000"'}),
    )
    assert r_stale.status_code == 409, r_stale.text
    body_stale = r_stale.json()
    assert body_stale["error"]["code"] == "theme_conflict"
    assert body_stale["error"]["current_etag"] == etag_v1
    assert body_stale["etag"] == etag_v1
    assert r_stale.headers.get("etag") == f'"{etag_v1}"'

    # 3. PUT /v1/themes/{id}/draft without If-Match -> 428
    d_no_if = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Draft 1")},
        headers=_theme_headers(a),
    )
    assert d_no_if.status_code == 428

    # 4. First PUT /draft requires published ETag when no draft exists yet
    d_bad_pub = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Draft 1")},
        headers=_theme_headers(a, {"If-Match": '"wrong-pub"'}),
    )
    assert d_bad_pub.status_code == 409
    assert d_bad_pub.json()["etag"] == etag_v1

    d_ok1 = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Draft 1")},
        headers=_theme_headers(a, {"If-Match": f'"{etag_v1}"'}),
    )
    assert d_ok1.status_code == 200, d_ok1.text
    draft_etag1 = d_ok1.json()["etag"]
    assert d_ok1.headers.get("etag") == f'"{draft_etag1}"'

    # 5. Second PUT /draft requires draft ETag (using published ETag now conflicts!)
    d_using_pub = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Draft 2")},
        headers=_theme_headers(a, {"If-Match": f'"{etag_v1}"'}),
    )
    assert d_using_pub.status_code == 409
    assert d_using_pub.json()["etag"] == draft_etag1

    d_ok2 = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("Draft 2")},
        headers=_theme_headers(a, {"If-Match": f'"{draft_etag1}"'}),
    )
    assert d_ok2.status_code == 200
    draft_etag2 = d_ok2.json()["etag"]

    # 6. POST /draft/publish without If-Match -> 428
    p_no_if = a.api.post(
        f"/v1/themes/{tid}/draft/publish",
        headers=_theme_headers(a),
    )
    assert p_no_if.status_code == 428

    # 7. POST /draft/publish with old draft ETag -> 409 with current draft ETag
    p_stale = a.api.post(
        f"/v1/themes/{tid}/draft/publish",
        headers=_theme_headers(a, {"If-Match": f'"{draft_etag1}"'}),
    )
    assert p_stale.status_code == 409
    assert p_stale.json()["etag"] == draft_etag2

    # 8. If published theme changes under the draft, publish returns 409 with published ETag
    rep = a.api.put(
        f"/v1/themes/{tid}",
        json={"theme": _make_theme("V2 Direct")},
        headers=_theme_headers(a, {"If-Match": f'"{etag_v1}"'}),
    )
    assert rep.status_code == 200
    etag_v2 = rep.json()["etag"]

    p_base_stale = a.api.post(
        f"/v1/themes/{tid}/draft/publish",
        headers=_theme_headers(a, {"If-Match": f'"{draft_etag2}"'}),
    )
    assert p_base_stale.status_code == 409
    assert p_base_stale.json()["etag"] == etag_v2


def test_hostile_import_returns_400_and_leaves_no_files(world) -> None:
    a = world.admin()
    themes_dir = user_themes_root(a.user_id)

    def _zip_bytes(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name_or_info, data in entries:
                zf.writestr(name_or_info, data)
        return buf.getvalue()

    valid_theme_bytes = json.dumps(_make_theme("Evil")).encode("utf-8")

    # 1. Path traversal
    zip_traversal = _zip_bytes([
        ("theme.json", valid_theme_bytes),
        ("../escape.txt", b"boom"),
    ])
    # 2. Symlink entry
    sym_info = zipfile.ZipInfo("LICENSES/link.txt")
    sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
    zip_symlink = _zip_bytes([
        ("theme.json", valid_theme_bytes),
        (sym_info, b"/etc/passwd"),
    ])
    # 3. Windows reserved name
    zip_win = _zip_bytes([
        ("theme.json", valid_theme_bytes),
        ("LICENSES/CON.txt", b"reserved"),
    ])
    # 4. Disguised SVG asset
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    import hashlib
    svg_sha = hashlib.sha256(svg).hexdigest()
    zip_svg = _zip_bytes([
        ("theme.json", valid_theme_bytes),
        (f"assets/{svg_sha}.png", svg),
    ])
    # 5. Not a zip at all
    not_zip = b"not a zip file"

    for label, payload in [
        ("traversal", zip_traversal),
        ("symlink", zip_symlink),
        ("win_reserved", zip_win),
        ("svg", zip_svg),
        ("not_zip", not_zip),
    ]:
        r = a.api.post(
            "/v1/themes/import",
            content=payload,
            headers=_theme_headers(a, {"Content-Type": "application/zip"}),
        )
        assert r.status_code == 400, (label, r.status_code, r.text)
        assert r.json()["error"]["code"] == "theme_package_invalid"
        _assert_no_disk_path_or_stack(r.text, world.home)

    # No theme folders or temp staging dirs left behind
    if themes_dir.exists():
        leftovers = [p.name for p in themes_dir.iterdir() if p.name != ".locks"]
        assert leftovers == [], f"Hostile imports left files behind: {leftovers}"


def test_streaming_body_size_limits_without_content_length(world) -> None:
    a = world.admin()
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Limit Target")},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201
    tid = created.json()["id"]

    # 1. JSON body streaming > 416 KB without Content-Length (TestClient + true ASGI chunk-stop proof)
    def _oversized_json_stream():
        chunk = b"a" * (64 * 1024)
        for _ in range(10):  # ~640 KB
            yield chunk

    r_json = a.api.post(
        "/v1/themes",
        content=_oversized_json_stream(),
        headers=_theme_headers(a, {"Content-Type": "application/json"}),
    )
    assert r_json.status_code == 413, r_json.text
    assert r_json.json()["error"]["code"] == "theme_payload_too_large"

    # 2. Asset streaming > 10 MB without Content-Length
    def _oversized_asset_stream():
        chunk = b"\x00" * (1024 * 1024)  # 1 MB per chunk
        for _ in range(12):  # 12 MB
            yield chunk

    r_asset = a.api.post(
        f"/v1/themes/{tid}/assets",
        content=_oversized_asset_stream(),
        headers=_theme_headers(a, {"Content-Type": "image/png"}),
    )
    assert r_asset.status_code == 413, r_asset.text
    assert r_asset.json()["error"]["code"] == "theme_payload_too_large"

    # 3. Import streaming > 40 MB without Content-Length
    def _oversized_import_stream():
        chunk = b"\x00" * (2 * 1024 * 1024)  # 2 MB per chunk
        for _ in range(22):  # 44 MB
            yield chunk

    r_imp = a.api.post(
        "/v1/themes/import",
        content=_oversized_import_stream(),
        headers=_theme_headers(a, {"Content-Type": "application/zip"}),
    )
    assert r_imp.status_code == 413, r_imp.text
    assert r_imp.json()["error"]["code"] == "theme_payload_too_large"

    # 4. True incremental ASGI receive proof (no Content-Length header; verifies the server stops
    # reading chunks right after exceeding each limit instead of buffering the whole stream).
    import anyio

    cookie_val = a.api.cookies.get("agentos_session")
    assert cookie_val

    async def _run_asgi_stream_limit(
        path: str,
        content_type: str,
        chunk_bytes: int,
        total_chunks: int,
    ) -> tuple[int, dict[str, Any], int]:
        headers = [
            (b"host", b"orin.test"),
            (b"origin", b"https://orin.test"),
            (b"cookie", f"agentos_session={cookie_val}".encode("ascii")),
            (b"x-csrf-token", a.csrf.encode("ascii")),
            (b"x-orin-theme-client", b"1"),
            (b"content-type", content_type.encode("ascii")),
        ]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("orin.test", 443),
        }
        chunk = b"x" * chunk_bytes
        chunks_read = 0

        async def _receive() -> dict[str, Any]:
            nonlocal chunks_read
            if chunks_read < total_chunks:
                chunks_read += 1
                return {
                    "type": "http.request",
                    "body": chunk,
                    "more_body": chunks_read < total_chunks,
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        status_code = 0
        body_parts: list[bytes] = []

        async def _send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                body_parts.append(message.get("body", b""))

        await world.app(scope, _receive, _send)
        return status_code, json.loads(b"".join(body_parts).decode("utf-8")), chunks_read

    st_j, body_j, read_j = anyio.run(
        _run_asgi_stream_limit, "/v1/themes", "application/json", 64 * 1024, 50
    )
    assert st_j == 413 and body_j["error"]["code"] == "theme_payload_too_large"
    assert read_j <= 8  # 7 * 64 KB = 448 KB > 416 KB

    st_a, body_a, read_a = anyio.run(
        _run_asgi_stream_limit, f"/v1/themes/{tid}/assets", "image/png", 1024 * 1024, 30
    )
    assert st_a == 413 and body_a["error"]["code"] == "theme_payload_too_large"
    assert read_a <= 12  # stopped at 11 MB > 10 MB

    st_i, body_i, read_i = anyio.run(
        _run_asgi_stream_limit, "/v1/themes/import", "application/zip", 2 * 1024 * 1024, 40
    )
    assert st_i == 413 and body_i["error"]["code"] == "theme_payload_too_large"
    assert read_i <= 22  # stopped at 42 MB > 40 MB


def test_full_lifecycle_assets_draft_publish_active_export_import_same_etag(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)

    # Initial active state
    act0 = a.api.get("/v1/themes/active")
    assert act0.status_code == 200
    assert act0.json() == {
        "revision": 0,
        "use_theme_layout": True,
        "refs": {"general": None, "chat": None, "code": None, "pulse": None},
        "themes": {},
        "missing": [],
    }

    # 1. Create theme (does not bump revision)
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Aconchego Café"), "css": "orin-button { opacity: 0.95; }"},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    doc1 = created.json()
    tid = doc1["id"]
    etag1 = doc1["etag"]
    assert doc1["css"] == "pending"
    assert doc1["css_sha256"] is not None
    assert a.api.get("/v1/themes/active").json()["revision"] == 0

    # Approve CSS in DB and verify summary + full doc switch css -> "approved"
    state_repo = ThemeStateRepository(world.engine)
    state_repo.approve_css(a.user_id, tid, doc1["css_sha256"])
    rev_after_approve = a.api.get("/v1/themes/active").json()["revision"]
    assert rev_after_approve == 1

    listed = a.api.get("/v1/themes")
    assert listed.status_code == 200
    list_body = listed.json()
    assert list_body["limits"] == {"themes": 100}
    assert len(list_body["themes"]) == 1
    assert list_body["themes"][0]["css"] == "approved"
    assert "css_sha256" not in list_body["themes"][0]
    assert a.api.get(f"/v1/themes/{tid}").json()["css"] == "approved"

    # 2. Upload asset (PNG) and verify asset headers + blur asset
    png = _make_png_bytes(64, 64, (20, 80, 140, 255))
    up = a.api.post(
        f"/v1/themes/{tid}/assets",
        content=png,
        headers=_theme_headers(a, {"Content-Type": "image/png"}),
    )
    assert up.status_code == 201, up.text
    asset = up.json()
    asset_name = asset["name"]
    asset_sha = asset_name.split(".", 1)[0]
    assert asset["kind"] == "image"
    assert asset["width"] == 64
    assert asset["height"] == 64

    got_asset = a.api.get(f"/v1/themes/{tid}/assets/{asset_name}")
    assert got_asset.status_code == 200
    assert got_asset.headers["content-type"] == "image/png"
    assert got_asset.headers["x-content-type-options"] == "nosniff"
    assert got_asset.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert got_asset.headers["cross-origin-resource-policy"] == "same-origin"
    assert got_asset.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert got_asset.headers.get("etag") == f'"{asset_name}"'
    assert "content-disposition" not in got_asset.headers

    # If-None-Match -> 304
    not_mod = a.api.get(
        f"/v1/themes/{tid}/assets/{asset_name}",
        headers={"If-None-Match": f'"{asset_name}"'},
    )
    assert not_mod.status_code == 304

    # Blurred derived asset
    blur_resp = a.api.get(f"/v1/themes/{tid}/assets/{asset_sha}.blur8.webp")
    assert blur_resp.status_code == 200
    assert blur_resp.headers["content-type"] == "image/webp"
    assert blur_resp.headers["content-security-policy"] == "default-src 'none'; sandbox"

    # 3. Draft referencing the uploaded asset (does NOT bump revision)
    draft_theme = _make_theme(
        "Aconchego Café",
        accent="#ff6b9d",
        images={"app-background": {"image": f"asset:{asset_sha}", "fit": "cover", "opacity": 0.4, "blur": 8}},
    )
    draft_put = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": draft_theme},
        headers=_theme_headers(a, {"If-Match": f'"{etag1}"'}),
    )
    assert draft_put.status_code == 200, draft_put.text
    draft_body = draft_put.json()
    draft_etag = draft_body["etag"]
    assert draft_body["origin"] == "user"
    assert draft_body["base_etag"] == etag1
    assert a.api.get("/v1/themes/active").json()["revision"] == rev_after_approve

    draft_get = a.api.get(f"/v1/themes/{tid}/draft")
    assert draft_get.status_code == 200
    assert draft_get.json()["etag"] == draft_etag

    # 4. Publish draft (bumps revision!)
    pub = a.api.post(
        f"/v1/themes/{tid}/draft/publish",
        headers=_theme_headers(a, {"If-Match": f'"{draft_etag}"'}),
    )
    assert pub.status_code == 200, pub.text
    pub_doc = pub.json()
    pub_etag = pub_doc["etag"]
    assert pub_etag == draft_etag
    assert pub_doc["draft"] is None
    assert pub.headers.get("etag") == f'"{pub_etag}"'
    rev_after_pub = a.api.get("/v1/themes/active").json()["revision"]
    assert rev_after_pub == rev_after_approve + 1

    # Draft is now gone -> GET /draft returns 404
    assert a.api.get(f"/v1/themes/{tid}/draft").status_code == 404

    # 5. Activate per mode (bumps revision!)
    act_put = a.api.put(
        "/v1/themes/active",
        json={"refs": {"general": "builtin:midnight", "chat": f"custom:{tid}"}, "use_theme_layout": False},
        headers=_theme_headers(a),
    )
    assert act_put.status_code == 200, act_put.text
    act_data = act_put.json()
    assert act_data["revision"] == rev_after_pub + 1
    assert act_data["use_theme_layout"] is False
    assert act_data["refs"] == {
        "general": "builtin:midnight",
        "chat": f"custom:{tid}",
        "code": None,
        "pulse": None,
    }
    # `themes` only includes custom/preset refs, NOT builtin
    assert set(act_data["themes"].keys()) == {f"custom:{tid}"}
    assert act_data["themes"][f"custom:{tid}"]["etag"] == pub_etag
    assert act_data["missing"] == []

    # 6. Export package (application/zip + sanitized ASCII & filename*)
    exp = a.api.get(f"/v1/themes/{tid}/export")
    assert exp.status_code == 200, exp.text
    assert exp.headers["content-type"] == "application/zip"
    cd = exp.headers["content-disposition"]
    assert cd.startswith("attachment; ")
    assert 'filename="Aconchego-Cafe.orintheme"' in cd
    m_star = re.search(r"filename\*=UTF-8''([^\s;]+)", cd)
    assert m_star is not None
    assert unquote(m_star.group(1)) == "Aconchego Café.orintheme"

    # 7. Import exported package into B -> EXACT SAME ETag!
    imp = b.api.post(
        "/v1/themes/import",
        content=exp.content,
        headers=_theme_headers(b, {"Content-Type": "application/zip"}),
    )
    assert imp.status_code == 201, imp.text
    imp_doc = imp.json()
    assert imp_doc["etag"] == pub_etag
    assert imp_doc["id"] != tid
    # Imported CSS must be pending (never auto-approved)
    assert imp_doc["css"] == "pending"

    # 8. Duplicate custom theme
    dup = a.api.post(
        f"/v1/themes/{tid}/duplicate",
        json={"name": "Copia Aconchego"},
        headers=_theme_headers(a),
    )
    assert dup.status_code == 201, dup.text
    assert dup.json()["id"] != tid
    assert dup.json()["name"] == "Copia Aconchego"
    assert dup.json()["css"] == "pending"


def test_delete_active_theme_and_missing_disk_cleanup(world) -> None:
    a = world.admin()
    t1 = a.api.post("/v1/themes", json={"theme": _make_theme("Ativo 1")}, headers=_theme_headers(a)).json()
    t2 = a.api.post("/v1/themes", json={"theme": _make_theme("Ativo 2")}, headers=_theme_headers(a)).json()
    id1, id2 = t1["id"], t2["id"]

    act = a.api.put(
        "/v1/themes/active",
        json={"refs": {"general": f"custom:{id1}", "code": f"custom:{id2}"}},
        headers=_theme_headers(a),
    )
    assert act.status_code == 200
    rev1 = act.json()["revision"]

    # Delete active theme via API -> clear_theme cleans refs & bumps revision
    deleted = a.api.delete(f"/v1/themes/{id1}", headers=_theme_headers(a))
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["revision"] == rev1 + 1

    act_after = a.api.get("/v1/themes/active").json()
    assert act_after["revision"] == rev1 + 1
    assert act_after["refs"]["general"] is None
    assert act_after["refs"]["code"] == f"custom:{id2}"
    assert act_after["missing"] == []

    # Simulate external deletion of id2 on disk -> GET /active reports missing AND clears ref
    import shutil
    shutil.rmtree(user_themes_root(a.user_id) / id2)

    act_missing = a.api.get("/v1/themes/active").json()
    assert act_missing["missing"] == [f"custom:{id2}"]
    assert act_missing["refs"]["code"] is None
    assert act_missing["revision"] == rev1 + 2

    # Subsequent GET /active has already cleaned the reference
    act_clean = a.api.get("/v1/themes/active").json()
    assert act_clean["missing"] == []
    assert act_clean["refs"]["code"] is None


def test_corrupted_theme_in_listing_get_and_active_not_deleted_or_cleared(world) -> None:
    a = world.admin()
    created = a.api.post("/v1/themes", json={"theme": _make_theme("Quebravel")}, headers=_theme_headers(a)).json()
    tid = created["id"]

    act = a.api.put(
        "/v1/themes/active",
        json={"refs": {"pulse": f"custom:{tid}"}},
        headers=_theme_headers(a),
    )
    assert act.status_code == 200
    rev_before = act.json()["revision"]

    # Corrupt theme.json on disk
    theme_json_path = user_themes_root(a.user_id) / tid / "theme.json"
    theme_json_path.write_text("{corrupted json", encoding="utf-8")

    # 1. Listing includes corrupted item with error.code == theme_corrupted, without leaking disk path
    listed = a.api.get("/v1/themes")
    assert listed.status_code == 200
    items = listed.json()["themes"]
    assert len(items) == 1
    assert items[0]["id"] == tid
    assert items[0]["error"]["code"] == "theme_corrupted"
    _assert_no_disk_path_or_stack(listed.text, world.home)

    # 2. GET /v1/themes/{id} returns 500 with code theme_corrupted and does NOT delete file
    got = a.api.get(f"/v1/themes/{tid}")
    assert got.status_code == 500, got.text
    assert got.json()["error"]["code"] == "theme_corrupted"
    _assert_no_disk_path_or_stack(got.text, world.home)
    assert theme_json_path.exists()

    # 3. GET /v1/themes/active reports it in `missing` and does NOT clear the reference!
    act_corrupt = a.api.get("/v1/themes/active")
    assert act_corrupt.status_code == 200
    body = act_corrupt.json()
    assert body["missing"] == [f"custom:{tid}"]
    assert body["refs"]["pulse"] == f"custom:{tid}"
    assert body["revision"] == rev_before
    assert f"custom:{tid}" not in body["themes"]
    assert theme_json_path.exists()


def test_db_failure_after_file_write_surfaces_error_and_active_returns_new_etag(world, monkeypatch) -> None:
    a = world.admin()
    created = a.api.post("/v1/themes", json={"theme": _make_theme("Before DB Fail")}, headers=_theme_headers(a)).json()
    tid = created["id"]
    old_etag = created["etag"]

    act = a.api.put(
        "/v1/themes/active",
        json={"refs": {"general": f"custom:{tid}"}},
        headers=_theme_headers(a),
    )
    assert act.status_code == 200

    # Make ThemeStateRepository.bump fail AFTER file write
    def _boom(_self, _user_id: str):
        raise RuntimeError("simulated database outage at C:/secret/db.sqlite")

    monkeypatch.setattr(ThemeStateRepository, "bump", _boom)

    r_put = a.api.put(
        f"/v1/themes/{tid}",
        json={"theme": _make_theme("After DB Fail", accent="#22ddaa")},
        headers=_theme_headers(a, {"If-Match": f'"{old_etag}"'}),
    )
    assert r_put.status_code == 500, r_put.text
    assert r_put.json()["error"]["code"] == "theme_state_error"
    assert "C:/secret/db.sqlite" not in r_put.text
    _assert_no_disk_path_or_stack(r_put.text, world.home)

    # Even though DB bump failed, the file write succeeded first and GET /active returns the NEW ETag!
    act_after = a.api.get("/v1/themes/active")
    assert act_after.status_code == 200
    new_etag = act_after.json()["themes"][f"custom:{tid}"]["etag"]
    assert new_etag != old_etag
    assert act_after.json()["themes"][f"custom:{tid}"]["name"] == "After DB Fail"


def test_preset_routes_and_duplicate_preset(world, tmp_path: Path) -> None:
    a = world.admin()

    # Create a temporary preset directory and attach PresetStore to services
    presets_root = tmp_path / "custom_presets"
    slug_dir = presets_root / "cyber-test"
    (slug_dir / "assets").mkdir(parents=True)
    png = _make_png_bytes(32, 32, (255, 0, 180, 255))
    import hashlib
    sha = hashlib.sha256(png).hexdigest()
    (slug_dir / "assets" / f"{sha}.png").write_bytes(png)
    preset_theme = _make_theme(
        "Cyber Test",
        accent="#ff00b4",
        images={"app-background": {"image": f"asset:{sha}", "fit": "cover"}},
    )
    (slug_dir / "theme.json").write_text(json.dumps(preset_theme), encoding="utf-8")
    world.services.theme_preset_store = PresetStore(presets_root, derived_cache_dir=tmp_path / "preset_cache")

    # 1. GET /v1/theme-presets
    r_list = a.api.get("/v1/theme-presets")
    assert r_list.status_code == 200, r_list.text
    presets = r_list.json()["presets"]
    assert len(presets) == 1
    assert presets[0]["id"] == "cyber-test"
    assert presets[0]["ref"] == "preset:cyber-test"
    assert presets[0]["css"] == "none"

    # 2. GET /v1/theme-presets/{slug}
    r_get = a.api.get("/v1/theme-presets/cyber-test")
    assert r_get.status_code == 200
    assert r_get.json()["theme"]["name"] == "Cyber Test"
    assert r_get.headers.get("etag") == f'"{r_get.json()["etag"]}"'

    # 3. GET /v1/theme-presets/{slug}/assets/{asset_name}
    r_asset = a.api.get(f"/v1/theme-presets/cyber-test/assets/{sha}.png")
    assert r_asset.status_code == 200
    assert r_asset.headers["content-type"] == "image/png"
    assert r_asset.headers["x-content-type-options"] == "nosniff"
    assert r_asset.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r_asset.headers["cross-origin-resource-policy"] == "same-origin"
    assert r_asset.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert "content-disposition" not in r_asset.headers

    # 4. Activate preset in /v1/themes/active
    r_act = a.api.put(
        "/v1/themes/active",
        json={"refs": {"code": "preset:cyber-test"}},
        headers=_theme_headers(a),
    )
    assert r_act.status_code == 200
    assert "preset:cyber-test" in r_act.json()["themes"]

    # 5. Duplicate preset into user's custom themes
    r_dup = a.api.post(
        "/v1/theme-presets/cyber-test/duplicate",
        json={"name": "Meu Cyber"},
        headers=_theme_headers(a),
    )
    assert r_dup.status_code == 201, r_dup.text
    assert r_dup.json()["name"] == "Meu Cyber"
    assert r_dup.json()["ref"].startswith("custom:thm_")
    assert sha in r_dup.json()["assets"]

    # Unknown preset -> 404
    assert a.api.get("/v1/theme-presets/does-not-exist").status_code == 404
    assert a.api.post("/v1/theme-presets/does-not-exist/duplicate", headers=_theme_headers(a)).status_code == 404


def test_sse_receives_theme_changed_after_draft_publish(world, tmp_path: Path) -> None:
    bus = ActivitySignalBus(
        pulse_path=tmp_path / "theme_routes_sse.pulse",
        poll_interval_seconds=0.02,
    )
    prev_bus = set_activity_signal_bus(bus)
    try:
        a = world.admin()
        created = a.api.post("/v1/themes", json={"theme": _make_theme("SSE Base")}, headers=_theme_headers(a)).json()
        tid = created["id"]
        etag1 = created["etag"]

        draft = a.api.put(
            f"/v1/themes/{tid}/draft",
            json={"theme": _make_theme("SSE Published", accent="#00e5ff")},
            headers=_theme_headers(a, {"If-Match": f'"{etag1}"'}),
        )
        assert draft.status_code == 200
        draft_etag = draft.json()["etag"]

        # Trigger publish shortly after SSE stream connects
        publish_result: dict[str, int] = {}

        def _publish_soon() -> None:
            time.sleep(0.15)
            r = a.api.post(
                f"/v1/themes/{tid}/draft/publish",
                headers=_theme_headers(a, {"If-Match": f'"{draft_etag}"'}),
            )
            publish_result["status"] = r.status_code

        thread = threading.Thread(target=_publish_soon, daemon=True)
        thread.start()

        resp = a.api.get("/v1/events/global?heartbeat_seconds=0.5&max_ticks=2")
        thread.join(timeout=3.0)
        assert resp.status_code == 200
        assert publish_result.get("status") == 200

        received_frames = _parse_sse(resp.text)
        theme_events = [f for f in received_frames if f.get("event") == "theme.changed"]
        assert len(theme_events) == 1
        assert theme_events[0]["id"] == "theme:1"
        assert theme_events[0]["data"] == {"revision": 1}
    finally:
        set_activity_signal_bus(prev_bus)
