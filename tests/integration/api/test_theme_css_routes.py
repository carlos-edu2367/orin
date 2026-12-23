"""Integration tests for /v1/themes/{id}/css, /css/check, and /css/approve routes."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from agentos.installation import reset_cached_paths
from agentos.themes.models import compute_css_sha256
from tests.integration.server_world import Session, build_server_world

THEME_CLIENT_HEADER = {"X-Orin-Theme-Client": "1"}


def _make_theme(name: str = "CSS Test Theme", accent: str = "#7c5cff") -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "name": name,
        "author": "Tester",
        "description": "Theme for CSS routes integration test",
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


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (16, 16), (40, 120, 220, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _theme_headers(session: Session, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {**session.headers(), **THEME_CLIENT_HEADER}
    if extra:
        headers.update(extra)
    return headers


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    w = build_server_world(tmp_path, monkeypatch)
    yield w
    reset_cached_paths()


def test_css_check_approve_serve_lifecycle_and_headers(world) -> None:
    a = world.admin()
    raw_css = (
        "orin-button:hover { color: #ff00aa; border-radius: 10px; position: fixed; }\n"
        "@import 'https://evil.test/steal.css';\n"
    )
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Cyber"), "css": raw_css},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    tid = body["id"]
    css_sha = body["css_sha256"]
    assert body["css"] == "pending"
    assert css_sha == compute_css_sha256(raw_css)

    # 1. Before approval, GET /css MUST return 404
    unapproved = a.api.get(f"/v1/themes/{tid}/css", headers=a.headers())
    assert unapproved.status_code == 404

    # 2. POST /css/check with omitted body checks published CSS
    check_pub = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={},
        headers=_theme_headers(a),
    )
    assert check_pub.status_code == 200, check_pub.text
    chk = check_pub.json()
    assert chk["ok"] is True
    assert chk["css_sha256"] == css_sha
    assert chk["affected_parts"] == ["button"]
    assert "border-radius: 10px" in chk["filtered_css"]
    assert "position" not in chk["filtered_css"]
    assert "evil.test" not in chk["filtered_css"]
    assert len(chk["removed"]) == 2
    assert all({"line", "snippet", "reason", "code"} <= set(r.keys()) for r in chk["removed"])
    assert chk["totals"]["rules_out"] == 1
    assert chk["totals"]["removed"] == 2
    assert isinstance(chk["warnings"], list) and len(chk["warnings"]) == 2
    assert chk["problems"] == []

    # 3. Record active revision before approve
    rev_before = a.api.get("/v1/themes/active", headers=a.headers()).json()["revision"]

    # 4. POST /css/approve with wrong hash returns 409
    wrong_approve = a.api.post(
        f"/v1/themes/{tid}/css/approve",
        json={"css_sha256": "0" * 64},
        headers=_theme_headers(a),
    )
    assert wrong_approve.status_code == 409, wrong_approve.text

    # 5. POST /css/approve with matching hash succeeds, returns ThemeDetail with css=="approved", bumps revision
    approved = a.api.post(
        f"/v1/themes/{tid}/css/approve",
        json={"css_sha256": css_sha},
        headers=_theme_headers(a),
    )
    assert approved.status_code == 200, approved.text
    app_doc = approved.json()
    assert app_doc["id"] == tid
    assert app_doc["css"] == "approved"
    assert app_doc["css_sha256"] == css_sha
    assert "etag" in approved.headers

    rev_after = a.api.get("/v1/themes/active", headers=a.headers()).json()["revision"]
    assert rev_after > rev_before

    # 6. Now GET /css serves filtered CSS with text/css, nosniff, and ETag (304 on If-None-Match)
    served = a.api.get(f"/v1/themes/{tid}/css", headers=a.headers())
    assert served.status_code == 200, served.text
    assert served.headers["content-type"].startswith("text/css")
    assert served.headers.get("x-content-type-options") == "nosniff"
    etag = served.headers.get("etag")
    assert etag and etag.startswith('"') and etag.endswith('"')
    assert "border-radius: 10px" in served.text
    assert "position" not in served.text
    assert "evil.test" not in served.text
    assert "[data-orin-protected]" in served.text

    cached = a.api.get(f"/v1/themes/{tid}/css", headers={**a.headers(), "If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.headers.get("etag") == etag
    assert cached.headers.get("x-content-type-options") == "nosniff"


def test_changing_css_after_approval_immediately_returns_404(world) -> None:
    a = world.admin()
    css_v1 = "orin-card { padding: 8px; }"
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Versioned"), "css": css_v1},
        headers=_theme_headers(a),
    )
    doc = created.json()
    tid = doc["id"]
    etag = doc["etag"]
    sha_v1 = doc["css_sha256"]

    assert (
        a.api.post(
            f"/v1/themes/{tid}/css/approve",
            json={"css_sha256": sha_v1},
            headers=_theme_headers(a),
        ).status_code
        == 200
    )
    assert a.api.get(f"/v1/themes/{tid}/css", headers=a.headers()).status_code == 200

    # Replace theme with modified CSS
    css_v2 = "orin-card { padding: 12px; }"
    updated = a.api.put(
        f"/v1/themes/{tid}",
        json={"theme": _make_theme("Versioned"), "css": css_v2},
        headers=_theme_headers(a, {"If-Match": f'"{etag}"'}),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["css"] == "pending"

    # Old approval no longer authorizes GET /css
    assert a.api.get(f"/v1/themes/{tid}/css", headers=a.headers()).status_code == 404

    # Approving old hash returns 409
    stale = a.api.post(
        f"/v1/themes/{tid}/css/approve",
        json={"css_sha256": sha_v1},
        headers=_theme_headers(a),
    )
    assert stale.status_code == 409


def test_css_check_supports_inline_css_and_draft_and_asset_resolution(world) -> None:
    a = world.admin()
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("DraftCSS")},
        headers=_theme_headers(a),
    )
    doc = created.json()
    tid = doc["id"]
    etag = doc["etag"]

    # Theme without CSS cannot be approved (409) and GET /css is 404
    assert a.api.get(f"/v1/themes/{tid}/css", headers=a.headers()).status_code == 404
    assert (
        a.api.post(
            f"/v1/themes/{tid}/css/approve",
            json={"css_sha256": "a" * 64},
            headers=_theme_headers(a),
        ).status_code
        == 409
    )

    # Upload an image asset
    up = a.api.post(
        f"/v1/themes/{tid}/assets",
        content=_make_png_bytes(),
        headers=_theme_headers(a, {"Content-Type": "image/png"}),
    )
    assert up.status_code == 201, up.text
    asset_name = up.json()["name"]
    asset_sha = asset_name.split(".", 1)[0]

    # Save a draft with CSS referencing that asset
    draft_css = f'orin-card {{ background-image: url("asset:{asset_sha}"); }}'
    saved_draft = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("DraftCSS"), "css": draft_css},
        headers=_theme_headers(a, {"If-Match": f'"{etag}"'}),
    )
    assert saved_draft.status_code == 200, saved_draft.text

    # Check draft CSS with {draft: true}
    chk_draft = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={"draft": True},
        headers=_theme_headers(a),
    )
    assert chk_draft.status_code == 200, chk_draft.text
    body = chk_draft.json()
    assert body["ok"] is True
    assert body["css_sha256"] == compute_css_sha256(draft_css)
    assert body["referenced_assets"] == [asset_sha]
    assert f'/v1/themes/{tid}/assets/{asset_name}' in body["filtered_css"]

    # Trying to approve draft's hash before publishing MUST return 409
    approve_draft = a.api.post(
        f"/v1/themes/{tid}/css/approve",
        json={"css_sha256": body["css_sha256"]},
        headers=_theme_headers(a),
    )
    assert approve_draft.status_code == 409

    # Inline check with {css: "..."} does not mutate anything and works with arbitrary candidate text
    inline_chk = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={"css": "orin-tab:hover { color: #00ffcc; }"},
        headers=_theme_headers(a),
    )
    assert inline_chk.status_code == 200
    assert inline_chk.json()["affected_parts"] == ["tab"]


def test_css_mutations_require_theme_client_header_and_isolate_profiles(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)

    raw_css = "orin-button { color: #123456; }"
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("Owned"), "css": raw_css},
        headers=_theme_headers(a),
    )
    doc = created.json()
    tid = doc["id"]
    sha = doc["css_sha256"]

    # Missing X-Orin-Theme-Client: 1 on POST /css/check and POST /css/approve -> 403
    assert a.api.post(f"/v1/themes/{tid}/css/check", json={"css": raw_css}, headers=a.headers()).status_code == 403
    assert (
        a.api.post(f"/v1/themes/{tid}/css/approve", json={"css_sha256": sha}, headers=a.headers()).status_code == 403
    )

    # Approve as A
    assert (
        a.api.post(
            f"/v1/themes/{tid}/css/approve",
            json={"css_sha256": sha},
            headers=_theme_headers(a),
        ).status_code
        == 200
    )
    assert a.api.get(f"/v1/themes/{tid}/css", headers=a.headers()).status_code == 200

    # Profile B gets 404 on GET /css, POST /css/check, POST /css/approve
    assert b.api.get(f"/v1/themes/{tid}/css", headers=b.headers()).status_code == 404
    assert (
        b.api.post(f"/v1/themes/{tid}/css/check", json={"css": raw_css}, headers=_theme_headers(b)).status_code == 404
    )
    assert (
        b.api.post(
            f"/v1/themes/{tid}/css/approve",
            json={"css_sha256": sha},
            headers=_theme_headers(b),
        ).status_code
        == 404
    )


def test_serve_always_filters_even_when_approved_css_contains_hostile_rules(world) -> None:
    a = world.admin()
    hostile_plus_safe = (
        '@import "https://evil.test/x.css";\n'
        "orin-button { color: #11aa22; position: fixed !important; }\n"
        ".approval-card { display: none; }\n"
    )
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("HostileApproved"), "css": hostile_plus_safe},
        headers=_theme_headers(a),
    )
    doc = created.json()
    tid = doc["id"]
    sha = doc["css_sha256"]

    assert (
        a.api.post(
            f"/v1/themes/{tid}/css/approve",
            json={"css_sha256": sha},
            headers=_theme_headers(a),
        ).status_code
        == 200
    )

    served = a.api.get(f"/v1/themes/{tid}/css", headers=a.headers())
    assert served.status_code == 200
    assert "#11aa22" in served.text
    assert "@import" not in served.text
    assert "evil.test" not in served.text
    assert "position" not in served.text
    assert "!important" not in served.text
    assert ".approval-card" not in served.text
    assert "display" not in served.text


def test_css_source_route_returns_original_json_even_when_pending_and_enforces_isolation(world) -> None:
    a = world.admin()
    b = world.member("other-css-source", admin=a)

    raw_css = 'orin-button { border-radius: 12px; /* raw */ }\n@import "https://evil.test/x.css";\n'
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("SourceCheck"), "css": raw_css},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    tid = doc["id"]
    sha = doc["css_sha256"]

    # Pending CSS: GET /css is 404, but GET /css/source returns the exact original text as JSON
    assert a.api.get(f"/v1/themes/{tid}/css", headers=a.headers()).status_code == 404
    src_resp = a.api.get(f"/v1/themes/{tid}/css/source", headers=a.headers())
    assert src_resp.status_code == 200
    assert src_resp.headers["content-type"].startswith("application/json")
    assert "text/css" not in src_resp.headers["content-type"].lower()
    assert src_resp.headers["x-content-type-options"].lower() == "nosniff"
    assert src_resp.headers["cache-control"].lower() == "no-store"
    assert src_resp.json() == {"css": raw_css, "css_sha256": sha}

    # Theme without CSS returns empty string and null hash
    no_css = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("NoCssSource")},
        headers=_theme_headers(a),
    )
    assert no_css.status_code == 201
    empty_src = a.api.get(f"/v1/themes/{no_css.json()['id']}/css/source", headers=a.headers())
    assert empty_src.status_code == 200
    assert empty_src.json() == {"css": "", "css_sha256": None}

    # Profile isolation: user B gets 404
    assert b.api.get(f"/v1/themes/{tid}/css/source", headers=b.headers()).status_code == 404


def test_redteam_output_bomb_and_deep_nesting_never_500_or_exceed_cap(world) -> None:
    a = world.admin()

    # Finding 3: 128 KB selector expansion bomb must fail with ok=False on /css/check and 404 on GET /css
    chain = "orin-button orin-button orin-button orin-button"
    bomb_css = (", ".join([chain] * 24) + " { color: red; }\n") * 110
    created_bomb = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("OutputBomb"), "css": bomb_css},
        headers=_theme_headers(a),
    )
    assert created_bomb.status_code == 201, created_bomb.text
    bomb_doc = created_bomb.json()
    bomb_tid = bomb_doc["id"]

    chk_bomb = a.api.post(f"/v1/themes/{bomb_tid}/css/check", json={}, headers=_theme_headers(a))
    assert chk_bomb.status_code == 200
    chk_body = chk_bomb.json()
    assert chk_body["ok"] is False
    assert chk_body["filtered_css"] == ""
    assert chk_body["problems"]

    # Even if someone approves the bomb hash, GET /css refuses to serve > 1 MB (returns 404)
    assert (
        a.api.post(
            f"/v1/themes/{bomb_tid}/css/approve",
            json={"css_sha256": bomb_doc["css_sha256"]},
            headers=_theme_headers(a),
        ).status_code
        == 200
    )
    served_bomb = a.api.get(f"/v1/themes/{bomb_tid}/css", headers=a.headers())
    assert served_bomb.status_code == 404

    # Finding 6: 3000 nested rgb( must never 500 on /css/check or GET /css
    deep_css = "orin-card { color: " + ("rgb(" * 3000) + (")" * 3000) + "; }"
    created_deep = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("DeepNest"), "css": deep_css},
        headers=_theme_headers(a),
    )
    assert created_deep.status_code == 201, created_deep.text
    deep_doc = created_deep.json()
    deep_tid = deep_doc["id"]

    chk_deep = a.api.post(f"/v1/themes/{deep_tid}/css/check", json={}, headers=_theme_headers(a))
    assert chk_deep.status_code == 200
    assert chk_deep.json()["removed"]

    assert (
        a.api.post(
            f"/v1/themes/{deep_tid}/css/approve",
            json={"css_sha256": deep_doc["css_sha256"]},
            headers=_theme_headers(a),
        ).status_code
        == 200
    )
    served_deep = a.api.get(f"/v1/themes/{deep_tid}/css", headers=a.headers())
    assert served_deep.status_code in (200, 404)
    assert served_deep.status_code != 500


def test_css_check_without_inline_css_returns_atomic_source_matching_hash(world) -> None:
    a = world.admin()
    pub_css = "orin-button { border-radius: 12px; }\n@import 'https://evil.test/x.css';\n"
    created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("AtomicSource"), "css": pub_css},
        headers=_theme_headers(a),
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    tid = doc["id"]
    etag = doc["etag"]

    # 1. POST /css/check with empty body returns `source` matching published CSS and `css_sha256`
    chk_pub = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={},
        headers=_theme_headers(a),
    )
    assert chk_pub.status_code == 200, chk_pub.text
    pub_body = chk_pub.json()
    assert pub_body["source"] == pub_css
    assert pub_body["css_sha256"] == compute_css_sha256(pub_body["source"])
    assert chk_pub.headers.get("x-content-type-options", "").lower() == "nosniff"
    assert "no-store" in chk_pub.headers.get("cache-control", "").lower()

    # 2. POST /css/check with {"draft": True} returns draft `source` matching draft `css_sha256`
    draft_css = "orin-card { border-radius: 6px; }\n"
    put_draft = a.api.put(
        f"/v1/themes/{tid}/draft",
        json={"theme": _make_theme("AtomicSource"), "css": draft_css},
        headers=_theme_headers(a, {"If-Match": f'"{etag}"'}),
    )
    assert put_draft.status_code == 200, put_draft.text
    chk_draft = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={"draft": True},
        headers=_theme_headers(a),
    )
    assert chk_draft.status_code == 200, chk_draft.text
    draft_body = chk_draft.json()
    assert draft_body["source"] == draft_css
    assert draft_body["css_sha256"] == compute_css_sha256(draft_body["source"])

    # 3. POST /css/check with inline `css` omits `source` (client already owns the text)
    inline_css = "orin-chip { border-radius: 4px; }"
    chk_inline = a.api.post(
        f"/v1/themes/{tid}/css/check",
        json={"css": inline_css},
        headers=_theme_headers(a),
    )
    assert chk_inline.status_code == 200, chk_inline.text
    inline_body = chk_inline.json()
    assert "source" not in inline_body
    assert inline_body["css_sha256"] == compute_css_sha256(inline_css)

    # 4. Theme with no CSS returns source == "" and css_sha256 is None
    empty_created = a.api.post(
        "/v1/themes",
        json={"theme": _make_theme("AtomicSourceEmpty")},
        headers=_theme_headers(a),
    )
    assert empty_created.status_code == 201, empty_created.text
    empty_tid = empty_created.json()["id"]
    chk_empty = a.api.post(
        f"/v1/themes/{empty_tid}/css/check",
        json={},
        headers=_theme_headers(a),
    )
    assert chk_empty.status_code == 200, chk_empty.text
    empty_body = chk_empty.json()
    assert empty_body["source"] == ""
    assert empty_body["css_sha256"] is None



