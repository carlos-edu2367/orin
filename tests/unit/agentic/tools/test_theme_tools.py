"""Contract, isolation, conflict, image path safety and persistence tests for AI theme tools (Pacote 4C/4D)."""
from __future__ import annotations

import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.events import AgentActivityEvent, AgentActivityEventType
from agentos.agentic.models import sanitize_public_mapping
from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
from agentos.agentic.tools.public_names import PUBLIC_NAMES, internal_name, public_name
from agentos.agentic.tools.registry import default_registry
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.permissions.engine import READ_ONLY_TOOLS
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine
from agentos.installation import reset_cached_paths
from agentos.themes.palette import contrast_ratio
from agentos.themes.store import ThemeStore, user_themes_root


def _make_png(color: tuple[int, int, int] = (30, 80, 180), size: tuple[int, int] = (64, 64)) -> bytes:
    img = Image.new("RGB", size, color)
    for y in range(10, 30):
        for x in range(10, 30):
            img.putpixel((x, y), (240, 90, 150))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _minimal_theme(name: str = "Neon Dusk") -> dict:
    return {
        "schemaVersion": 1,
        "name": name,
        "author": "AI",
        "description": "Original synthwave-inspired theme",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#11131e",
                    "surface": "#1c2033",
                    "text": "#eef2ff",
                    "accent": "#ff5db1",
                }
            },
            "light": {
                "palette": {
                    "background": "#f6f7fb",
                    "surface": "#e8ebf5",
                    "text": "#161926",
                    "accent": "#b81e72",
                }
            },
        },
        "shape": {"bubble": {"shape": "cut", "tail": True}},
    }


@pytest.fixture()
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_root = tmp_path / "orin-data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ORIN_DATA_DIR", str(data_root))
    monkeypatch.setenv("AGENTOS_DATA_DIR", str(data_root))
    reset_cached_paths()
    yield data_root
    reset_cached_paths()


def _make_toolset(
    tmp_path: Path,
    *,
    user_id: str,
    code_mode_active: bool = False,
    read_only_mode: bool = False,
    permission_broker: ToolPermissionBroker | None = None,
    permission_mode: str | None = None,
    interactive_permissions: bool | None = None,
    unrestricted: bool = False,
) -> tuple[AgentToolset, ConversationWorkspace]:
    ws = ConversationWorkspace(tmp_path / "ws", f"conv-{user_id}", unrestricted=unrestricted)
    ts = AgentToolset(
        ws,
        user_id=user_id,
        code_mode_active=code_mode_active,
        read_only_mode=read_only_mode,
        permission_broker=permission_broker,
        permission_mode=permission_mode,
        interactive_permissions=interactive_permissions,
    )
    return ts, ws


def test_theme_tools_registered_public_names_descriptions_and_read_only() -> None:
    registry = default_registry()
    expected = {
        "list_themes": "ListThemes",
        "read_theme": "ReadTheme",
        "create_theme": "CreateTheme",
        "update_theme": "UpdateTheme",
    }
    for key, pub in expected.items():
        spec = registry.get(key)
        assert spec is not None, f"Missing spec for {key}"
        assert PUBLIC_NAMES[key] == pub
        assert public_name(key) == pub
        assert internal_name(pub) == key
        assert key in CODE_MODE_CORE_TOOLS

    # No apply, approve CSS, or delete theme tools may exist
    all_keys = {spec.key for spec in registry.specs()}
    for forbidden in ("apply_theme", "delete_theme", "approve_theme_css", "set_active_theme", "publish_theme"):
        assert forbidden not in all_keys

    # Read-only permissions match
    assert "list_themes" in READ_ONLY_TOOLS
    assert "read_theme" in READ_ONLY_TOOLS
    assert "create_theme" not in READ_ONLY_TOOLS
    assert "update_theme" not in READ_ONLY_TOOLS

    # Tool descriptions teach schema concepts and copyright guidance ONCE across the toolset
    create_desc = str(registry.get("create_theme").description).lower()
    update_desc = str(registry.get("update_theme").description).lower()
    assert "parts" in create_desc and "bubble-user" in create_desc
    assert "app-background" in create_desc and "images" in create_desc
    assert "manga" in create_desc and "pixel" in create_desc
    assert "token:--orin-" in create_desc
    assert "asset:" in create_desc
    assert "original" in create_desc
    # Guide must not be duplicated verbatim into UpdateTheme
    assert "bubble-user" not in update_desc
    assert "sticker-top-right" not in update_desc
    assert "createtheme" in update_desc


def test_theme_tools_available_in_chat_code_and_pulse_and_blocked_in_readonly_subagent(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    for code_mode in (False, True):
        ts, _ = _make_toolset(tmp_path, user_id="u-modes", code_mode_active=code_mode)
        names = {d.name for d in ts.definitions()}
        assert {"list_themes", "read_theme", "create_theme", "update_theme"} <= names

    ro_ts, _ = _make_toolset(tmp_path, user_id="u-modes", read_only_mode=True)
    ro_names = {d.name for d in ro_ts.definitions()}
    assert {"list_themes", "read_theme"} <= ro_names
    assert "create_theme" not in ro_names
    assert "update_theme" not in ro_names
    refused = ro_ts.invoke("create_theme", {"theme": _minimal_theme()})
    assert refused.status == "failed"


def test_create_list_read_and_refine_own_draft_twice(tmp_path: Path, isolated_data_dir: Path) -> None:
    ts, _ = _make_toolset(tmp_path, user_id="user-a")

    # CreateTheme publishes a new theme (not active) and emits theme_proposal
    created = ts.invoke(
        "create_theme",
        {"theme": _minimal_theme("Sakura Ink"), "css": ".bubble { opacity: 0.98; }"},
    )
    assert created.status == "succeeded", created.content
    proposal = created.payload["theme_proposal"]
    theme_id = proposal["theme_id"]
    assert proposal["action"] == "created"
    assert proposal["name"] == "Sakura Ink"
    assert proposal["has_draft"] is False
    assert proposal["has_pending_css"] is True
    assert set(proposal["preview"].keys()) == {"dark", "light"}

    # ListThemes shows it and CSS remains pending (never approved by tool)
    listed = ts.invoke("list_themes", {})
    assert listed.status == "succeeded"
    listed_data = json.loads(listed.content)
    assert any(item["id"] == theme_id and item["css"] == "pending" for item in listed_data["themes"])

    # ReadTheme returns compact editable version with theme first and no draft yet
    read_1 = ts.invoke("read_theme", {"theme_id": theme_id})
    assert read_1.status == "succeeded"
    r1 = json.loads(read_1.content)
    assert next(iter(r1.keys())) == "theme"
    assert r1["editable_source"] == "published"
    assert r1["published_etag"] == proposal["etag"]
    assert r1["editable_etag"] == proposal["etag"]
    assert r1["has_draft"] is False
    assert "draft" not in r1
    assert "css" not in r1
    assert r1["css_bytes"] > 0
    pub_etag = r1["editable_etag"]

    # First UpdateTheme writes to draft/ with origin="agent", leaving published untouched
    t_v2 = _minimal_theme("Sakura Ink v2")
    upd_1 = ts.invoke("update_theme", {"theme_id": theme_id, "etag": pub_etag, "theme": t_v2})
    assert upd_1.status == "succeeded", upd_1.content
    p_u1 = upd_1.payload["theme_proposal"]
    assert p_u1["action"] == "updated"
    assert p_u1["has_draft"] is True
    assert p_u1["draft_origin"] == "agent"
    assert p_u1["base_etag"] == pub_etag
    draft_etag_1 = p_u1["etag"]
    assert draft_etag_1 != pub_etag

    # Published theme is STILL Sakura Ink (not mutated directly)
    store = ThemeStore(user_themes_root("user-a"))
    assert store.get_theme(theme_id)["name"] == "Sakura Ink"
    assert store.get_draft(theme_id)["origin"] == "agent"

    # ReadTheme returns ONLY the editable draft (compact, theme first)
    read_2 = ts.invoke("read_theme", {"theme_id": theme_id})
    assert read_2.status == "succeeded"
    r2 = json.loads(read_2.content)
    assert next(iter(r2.keys())) == "theme"
    assert r2["editable_source"] == "draft"
    assert r2["theme"]["name"] == "Sakura Ink v2"
    assert r2["has_draft"] is True
    assert r2["draft_origin"] == "agent"
    assert r2["editable_etag"] == draft_etag_1
    assert r2["published_etag"] == pub_etag
    assert r2["draft_base_etag"] == pub_etag
    assert r2["draft_base_stale"] is False
    assert "draft" not in r2

    # Second UpdateTheme refines the agent's own draft using draft_etag_1
    t_v3 = _minimal_theme("Sakura Ink v3")
    upd_2 = ts.invoke("update_theme", {"theme_id": theme_id, "etag": draft_etag_1, "theme": t_v3})
    assert upd_2.status == "succeeded", upd_2.content
    p_u2 = upd_2.payload["theme_proposal"]
    assert p_u2["name"] == "Sakura Ink v3"
    assert p_u2["draft_origin"] == "agent"
    assert p_u2["etag"] != draft_etag_1

    # Using stale draft_etag_1 now fails with conflict
    stale = ts.invoke("update_theme", {"theme_id": theme_id, "etag": draft_etag_1, "theme": t_v3})
    assert stale.status == "failed"
    assert stale.error_code == "THEME_CONFLICT"


def test_update_theme_returns_conflict_when_user_owns_draft(tmp_path: Path, isolated_data_dir: Path) -> None:
    ts, _ = _make_toolset(tmp_path, user_id="user-conflict")
    created = ts.invoke("create_theme", {"theme": _minimal_theme("Orig")})
    theme_id = created.payload["theme_proposal"]["theme_id"]

    # Person saves their own draft via ThemeStore
    store = ThemeStore(user_themes_root("user-conflict"))
    user_draft = store.save_draft(
        theme_id,
        _minimal_theme("Edited by person"),
        origin="user",
        expected_etag=created.payload["theme_proposal"]["etag"],
    )

    # Agent tries to update with the draft etag -> conflict because origin=="user"
    res = ts.invoke(
        "update_theme",
        {"theme_id": theme_id, "etag": user_draft["etag"], "theme": _minimal_theme("Agent hijack")},
    )
    assert res.status == "failed"
    assert res.error_code == "THEME_CONFLICT"
    assert store.get_draft(theme_id)["theme"]["name"] == "Edited by person"


def test_theme_tools_write_strictly_inside_user_themes_root(
    tmp_path: Path, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_cwd = tmp_path / "clean-cwd"
    empty_cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(empty_cwd)

    ts, _ = _make_toolset(tmp_path, user_id="user-root-check")
    created = ts.invoke("create_theme", {"theme": _minimal_theme("Root Scoped")})
    assert created.status == "succeeded", created.content
    theme_id = created.payload["theme_proposal"]["theme_id"]

    expected_root = user_themes_root("user-root-check").resolve()
    assert expected_root.is_relative_to(isolated_data_dir.resolve())
    assert (expected_root / theme_id).is_dir()
    # Nothing may be created in CWD or outside the user's themes root
    assert list(empty_cwd.iterdir()) == []
    assert not (isolated_data_dir / "user-root-check").exists()


def test_theme_tools_isolate_users_strictly(tmp_path: Path, isolated_data_dir: Path) -> None:
    ts_a, _ = _make_toolset(tmp_path, user_id="alice")
    ts_b, _ = _make_toolset(tmp_path, user_id="bob")

    created_a = ts_a.invoke("create_theme", {"theme": _minimal_theme("Alice Secret Theme")})
    assert created_a.status == "succeeded"
    theme_id = created_a.payload["theme_proposal"]["theme_id"]

    # Bob's list does not contain Alice's theme
    bob_list = json.loads(ts_b.invoke("list_themes", {}).content)
    assert all(item["id"] != theme_id for item in bob_list["themes"])

    # Bob cannot read or update Alice's theme
    bob_read = ts_b.invoke("read_theme", {"theme_id": theme_id})
    assert bob_read.status == "failed"
    assert bob_read.error_code == "THEME_NOT_FOUND"

    bob_update = ts_b.invoke(
        "update_theme",
        {"theme_id": theme_id, "etag": created_a.payload["theme_proposal"]["etag"], "theme": _minimal_theme("Stolen")},
    )
    assert bob_update.status == "failed"
    assert bob_update.error_code == "THEME_NOT_FOUND"


def test_create_theme_schema_errors_return_problem_paths(tmp_path: Path, isolated_data_dir: Path) -> None:
    ts, _ = _make_toolset(tmp_path, user_id="user-schema")
    bad = _minimal_theme("Bad")
    bad["shape"] = {"bubble": {"shape": "hexagon"}}
    bad["unknownExtraField"] = 123

    res = ts.invoke("create_theme", {"theme": bad})
    assert res.status == "failed"
    assert res.error_code == "THEME_VALIDATION_ERROR"
    body = json.loads(res.content)
    assert isinstance(body["problems"], list) and len(body["problems"]) >= 1
    assert all("path" in p and "message" in p for p in body["problems"])


def test_create_theme_with_workspace_image_extracts_palette_and_normalizes_asset(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    ts, ws = _make_toolset(tmp_path, user_id="user-img")
    img_file = ws.root / ".orin" / "uploads" / "wallpaper.png"
    img_file.parent.mkdir(parents=True, exist_ok=True)
    img_file.write_bytes(_make_png((20, 40, 120), (160, 120)))

    # Omit variants: server extracts dark + light palettes automatically from the image
    res = ts.invoke(
        "create_theme",
        {
            "theme": {"schemaVersion": 1, "name": "From Wallpaper"},
            "workspace_images": {"app-background": "workspace://.orin/uploads/wallpaper.png"},
        },
    )
    assert res.status == "succeeded", res.content
    proposal = res.payload["theme_proposal"]
    theme_id = proposal["theme_id"]

    store = ThemeStore(user_themes_root("user-img"))
    detail = store.get_theme(theme_id)
    bg_ref = detail["theme"]["images"]["app-background"]["image"]
    assert bg_ref.startswith("asset:")
    assert len(detail["assets"]) == 1
    for variant_name in ("dark", "light"):
        pal = detail["theme"]["variants"][variant_name]["palette"]
        assert contrast_ratio(pal["text"], pal["background"]) >= 4.5
        assert contrast_ratio(pal["accent"], pal["background"]) >= 4.5


def test_hostile_image_paths_are_rejected(tmp_path: Path, isolated_data_dir: Path) -> None:
    outside_img = tmp_path / "secret.png"
    outside_img.write_bytes(_make_png())

    ts, ws = _make_toolset(tmp_path, user_id="user-hostile")

    # 1. Parent traversal
    res_trav = ts.invoke(
        "create_theme",
        {
            "theme": {"schemaVersion": 1, "name": "Escape1"},
            "workspace_images": {"app-background": "../../secret.png"},
        },
    )
    assert res_trav.status == "failed"

    # 2. Absolute path outside workspace
    res_abs = ts.invoke(
        "create_theme",
        {
            "theme": {"schemaVersion": 1, "name": "Escape2"},
            "workspace_images": {"app-background": str(outside_img)},
        },
    )
    assert res_abs.status == "failed"

    # 3. Respects turn read permission rules (deny Read(private/**))
    private_img = ws.root / "private" / "photo.png"
    private_img.parent.mkdir(parents=True, exist_ok=True)
    private_img.write_bytes(_make_png())
    broker = ToolPermissionBroker(ws, cli_settings={"permissions": {"deny": ["Read(private/**)"]}})
    ts_perm, _ = _make_toolset(
        tmp_path,
        user_id="user-hostile",
        permission_broker=broker,
        permission_mode="bypass_permissions",
        interactive_permissions=False,
    )
    res_perm = ts_perm.invoke(
        "create_theme",
        {
            "theme": {"schemaVersion": 1, "name": "Blocked"},
            "workspace_images": {"app-background": "private/photo.png"},
        },
    )
    assert res_perm.status == "failed"
    assert res_perm.error_code in {"PERMISSION_DENIED", "INVALID_ARGUMENTS"}

    # 4. Symlink / junction inside workspace is rejected (real symlink if OS allows, plus explicit _is_link guard)
    link_path = ws.root / "link.png"
    try:
        os.symlink(outside_img, link_path)
    except OSError:
        # On Windows without Developer Mode, test directory junction (which needs no admin)
        target_dir = tmp_path / "outside_dir"
        target_dir.mkdir(exist_ok=True)
        (target_dir / "pic.png").write_bytes(_make_png())
        junction_dir = ws.root / "linked_dir"
        import subprocess
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction_dir), str(target_dir)],
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0
        res_junc = ts.invoke(
            "create_theme",
            {
                "theme": {"schemaVersion": 1, "name": "EscapeJunc"},
                "workspace_images": {"app-background": "linked_dir/pic.png"},
            },
        )
        assert res_junc.status == "failed"
    else:
        res_link = ts.invoke(
            "create_theme",
            {
                "theme": {"schemaVersion": 1, "name": "Escape3"},
                "workspace_images": {"app-background": "link.png"},
            },
        )
        assert res_link.status == "failed"


def test_theme_proposal_survives_sanitize_and_activity_persistence(tmp_path: Path) -> None:
    payload = {
        "tool_kind": "theme",
        "theme_action": "created",
        "theme_proposal": {
            "theme_id": "thm_1234567890abcdef",
            "ref": "custom:thm_1234567890abcdef",
            "name": "Sakura Ink",
            "description": "Original anime ink style",
            "action": "created",
            "etag": "a" * 64,
            "base_etag": "a" * 64,
            "has_draft": False,
            "draft_origin": None,
            "has_pending_css": True,
            "variants": ["dark", "light"],
            "preview": {
                "dark": {
                    "background": "#11131e",
                    "surface": "#1c2033",
                    "text": "#eef2ff",
                    "accent": "#ff5db1",
                },
                "light": {
                    "background": "#f6f7fb",
                    "surface": "#e8ebf5",
                    "text": "#161926",
                    "accent": "#b81e72",
                },
            },
        },
    }
    sanitized = sanitize_public_mapping(payload)
    tp = sanitized["theme_proposal"]
    assert tp["theme_id"] == "thm_1234567890abcdef"
    assert tp["preview"]["dark"]["accent"] == "#ff5db1"
    assert tp["has_pending_css"] is True

    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'act.db').as_posix()}")
    try:
        metadata.create_all(engine)
        store = PostgresAgenticActivityStore(engine, cursor_secret="test-secret")
        event = AgentActivityEvent(
            event_id="evt-theme-1",
            conversation_id="conv-1",
            turn_id="turn-1",
            execution_id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            agent_id="main",
            parent_agent_id=None,
            event_type=AgentActivityEventType.TOOL_FINISHED,
            sequence=1,
            summary="Tema criado: Sakura Ink",
            payload=payload,
            created_at=datetime.now(UTC),
        )
        store.append(event)
        page = store.list_events("user-1", "conv-1")
        assert len(page.events) == 1
        reloaded = page.events[0].payload["theme_proposal"]
        assert reloaded["theme_id"] == "thm_1234567890abcdef"
        assert reloaded["etag"] == "a" * 64
        assert reloaded["preview"]["light"]["background"] == "#f6f7fb"
    finally:
        engine.dispose()


def test_read_theme_all_presets_large_css_and_oversized_section_guidance(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    """Finding 4: ReadTheme returns compact, valid, complete JSON for all 4 presets and never truncates JSON."""
    ts, _ = _make_toolset(tmp_path, user_id="user-presets")
    store = ThemeStore(user_themes_root("user-presets"))

    for slug in ("aconchegante", "manga", "neon", "pixel"):
        dup = store.duplicate_preset(slug)
        res = ts.invoke("read_theme", {"theme_id": dup["id"]})
        assert res.status == "succeeded", f"{slug}: {res.content}"
        parsed = json.loads(res.content)
        assert next(iter(parsed.keys())) == "theme", f"{slug}: theme must come first"
        assert parsed["theme"] == dup["theme"], f"{slug}: theme document must be complete"
        assert "preview" not in parsed
        assert "css" not in parsed
        for asset_info in (parsed.get("assets") or {}).values():
            assert "luma" not in asset_info

    # Theme with ~120 KB CSS: default ReadTheme omits CSS text and succeeds with full theme
    big_css = "/* pad */\n" + (".orin-pad { opacity: 0.99; }\n" * 4400)
    assert len(big_css.encode("utf-8")) > 100_000
    created_big = store.create_theme(_minimal_theme("Big CSS"), css=big_css)
    read_default = ts.invoke("read_theme", {"theme_id": created_big["id"]})
    assert read_default.status == "succeeded", read_default.content
    parsed_default = json.loads(read_default.content)
    assert parsed_default["theme"]["name"] == "Big CSS"
    assert parsed_default["css_bytes"] == len(big_css.encode("utf-8"))
    assert "css" not in parsed_default

    # Requesting include_css=True when output exceeds budget returns a clear structured error, NEVER cut JSON
    read_too_big = ts.invoke("read_theme", {"theme_id": created_big["id"], "include_css": True})
    assert read_too_big.status == "failed"
    assert read_too_big.error_code == "THEME_OUTPUT_TOO_LARGE"
    err_body = json.loads(read_too_big.content)
    assert "section" in err_body["message"].lower()
    assert err_body["editable_etag"] == created_big["etag"]
    assert isinstance(err_body.get("available_sections"), dict)

    # Reading by section works cleanly
    read_sec = ts.invoke("read_theme", {"theme_id": created_big["id"], "section": "variants"})
    assert read_sec.status == "succeeded", read_sec.content
    sec_body = json.loads(read_sec.content)
    assert sec_body["section"] == "variants"
    assert "dark" in sec_body["data"] and "light" in sec_body["data"]


def test_update_theme_stale_agent_draft_base_returns_conflict_and_allows_explicit_rebase(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    """Finding 5: Stale agent draft base_etag returns instructive conflict and supports explicit rebase."""
    ts, _ = _make_toolset(tmp_path, user_id="user-rebase")
    created = ts.invoke("create_theme", {"theme": _minimal_theme("Base v1")})
    assert created.status == "succeeded"
    theme_id = created.payload["theme_proposal"]["theme_id"]
    etag_v1 = created.payload["theme_proposal"]["etag"]

    # Agent creates a draft based on v1
    upd_1 = ts.invoke("update_theme", {"theme_id": theme_id, "etag": etag_v1, "theme": _minimal_theme("Agent v1")})
    assert upd_1.status == "succeeded"
    draft_etag_1 = upd_1.payload["theme_proposal"]["etag"]

    # Meanwhile the published theme changes (e.g. edited and published by the user)
    store = ThemeStore(user_themes_root("user-rebase"))
    pub_v2 = store.replace_theme(theme_id, _minimal_theme("Published v2"), expected_etag=etag_v1)
    etag_v2 = pub_v2["etag"]
    assert etag_v2 != etag_v1

    # Refining the agent draft WITHOUT rebasing must fail with conflict and clear instructions
    stale_upd = ts.invoke(
        "update_theme",
        {"theme_id": theme_id, "etag": draft_etag_1, "theme": _minimal_theme("Agent v2 stale")},
    )
    assert stale_upd.status == "failed"
    assert stale_upd.error_code == "THEME_CONFLICT"
    assert "base_etag" in stale_upd.content
    assert "ReadTheme" in stale_upd.content or "read_theme" in stale_upd.content

    # Agent re-reads the theme, sees draft_base_stale=True and new published_etag
    re_read = ts.invoke("read_theme", {"theme_id": theme_id})
    assert re_read.status == "succeeded"
    rr = json.loads(re_read.content)
    assert rr["draft_base_stale"] is True
    assert rr["published_etag"] == etag_v2
    assert rr["editable_etag"] == draft_etag_1

    # Agent explicitly rebases with base_etag=etag_v2
    rebased = ts.invoke(
        "update_theme",
        {
            "theme_id": theme_id,
            "etag": draft_etag_1,
            "base_etag": etag_v2,
            "theme": _minimal_theme("Agent v2 rebased"),
        },
    )
    assert rebased.status == "succeeded", rebased.content
    assert rebased.payload["theme_proposal"]["base_etag"] == etag_v2

    # Publishing the rebased draft now succeeds cleanly!
    published = store.publish_draft(theme_id, expected_draft_etag=rebased.payload["theme_proposal"]["etag"])
    assert published["name"] == "Agent v2 rebased"


def test_workspace_images_enforces_12_limit_before_reading_and_caches_by_resolved_path(
    tmp_path: Path, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 6: >12 workspace_images rejected before decoding; duplicate paths decoded only once."""
    import agentos.agentic.tools.orin.themes as themes_mod

    ts, ws = _make_toolset(tmp_path, user_id="user-img-limit")
    img_file = ws.root / "art.png"
    img_file.write_bytes(_make_png((40, 90, 170), (64, 64)))

    calls = 0
    real_normalize = themes_mod.normalize_image

    def spy_normalize(data: bytes, *args, **kwargs):
        nonlocal calls
        calls += 1
        return real_normalize(data, *args, **kwargs)

    monkeypatch.setattr(themes_mod, "normalize_image", spy_normalize)

    # 13 entries must be rejected UP FRONT without decoding a single image
    too_many = {f"alias{i}": "art.png" for i in range(13)}
    res_over = ts.invoke(
        "create_theme",
        {"theme": _minimal_theme("Too Many"), "workspace_images": too_many},
    )
    assert res_over.status == "failed"
    assert res_over.error_code == "INVALID_ARGUMENTS"
    assert calls == 0

    # 4 aliases + palette_image pointing to the same resolved file must normalize only ONCE
    res_dedup = ts.invoke(
        "create_theme",
        {
            "theme": {"schemaVersion": 1, "name": "Cached Path"},
            "workspace_images": {
                "app-background": "art.png",
                "chat-background": "./art.png",
                "mascot": "workspace://art.png",
                "sticker-top-right": "art.png",
            },
            "palette_image": "art.png",
        },
    )
    assert res_dedup.status == "succeeded", res_dedup.content
    assert calls == 1


def test_failed_update_theme_leaves_no_orphan_assets(tmp_path: Path, isolated_data_dir: Path) -> None:
    """Minor: invalid UpdateTheme with workspace_images must validate BEFORE writing assets."""
    ts, ws = _make_toolset(tmp_path, user_id="user-orphan")
    created = ts.invoke("create_theme", {"theme": _minimal_theme("Clean Base")})
    assert created.status == "succeeded"
    theme_id = created.payload["theme_proposal"]["theme_id"]
    etag = created.payload["theme_proposal"]["etag"]

    img_file = ws.root / "bg.png"
    img_file.write_bytes(_make_png((50, 110, 200), (64, 64)))

    invalid_theme = _minimal_theme("Broken Update")
    invalid_theme["shape"] = {"bubble": {"shape": "not-a-valid-shape"}}

    res = ts.invoke(
        "update_theme",
        {
            "theme_id": theme_id,
            "etag": etag,
            "theme": invalid_theme,
            "workspace_images": {"app-background": "bg.png"},
        },
    )
    assert res.status == "failed"
    assert res.error_code == "THEME_VALIDATION_ERROR"

    assets_dir = user_themes_root("user-orphan") / theme_id / "assets"
    remaining = list(assets_dir.iterdir()) if assets_dir.exists() else []
    assert remaining == [], f"Orphan assets left behind: {remaining}"


def test_read_theme_css_section_supports_offset_and_limit_for_large_css(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    """Round 2 Minor (4): section='css' supports offset/limit so large CSS can be read in full."""
    ts, _ = _make_toolset(tmp_path, user_id="user-big-css")
    store = ThemeStore(user_themes_root("user-big-css"))
    big_css = "".join(f".c{i}{{color:red}}\n" for i in range(5000))
    assert len(big_css) > 80_000
    tid = store.create_theme_with_files(_minimal_theme("Huge CSS"), css=big_css)["id"]

    # Default section='css' returns the first page safely within budget and can be iterated to read everything
    chunks: list[str] = []
    offset: int | None = None
    pages = 0
    while True:
        args: dict[str, object] = {"theme_id": tid, "section": "css"}
        if offset is not None:
            args["offset"] = offset
        res = ts.invoke("read_theme", args)
        assert res.status == "succeeded", res.content
        body = json.loads(res.content)
        assert body["section"] == "css"
        assert body["css_total_chars"] == len(big_css)
        assert body["css_offset"] == (0 if offset is None else offset)
        assert body["css_length"] == len(body["css"])
        chunks.append(body["css"])
        pages += 1
        assert pages < 20, "pagination did not converge"
        if not body["css_has_more"]:
            assert body["css_next_offset"] is None
            break
        offset = body["css_next_offset"]
        assert isinstance(offset, int) and offset > body["css_offset"]
    assert "".join(chunks) == big_css
    assert pages >= 2

    # Explicit offset + limit slices exact characters
    sliced = ts.invoke("read_theme", {"theme_id": tid, "section": "css", "offset": 120, "limit": 250})
    assert sliced.status == "succeeded", sliced.content
    sbody = json.loads(sliced.content)
    assert sbody["css"] == big_css[120:370]
    assert sbody["css_offset"] == 120
    assert sbody["css_length"] == 250
    assert sbody["css_next_offset"] == 370
    assert sbody["css_has_more"] is True

    # Invalid offset/limit rejected
    bad_off = ts.invoke("read_theme", {"theme_id": tid, "section": "css", "offset": -1})
    assert bad_off.status == "failed" and bad_off.error_code == "INVALID_ARGUMENTS"
    bad_lim = ts.invoke("read_theme", {"theme_id": tid, "section": "css", "limit": 0})
    assert bad_lim.status == "failed" and bad_lim.error_code == "INVALID_ARGUMENTS"

    # Explicit limit above budget still returns structured THEME_OUTPUT_TOO_LARGE (never cut JSON)
    too_wide = ts.invoke("read_theme", {"theme_id": tid, "section": "css", "offset": 0, "limit": 90_000})
    assert too_wide.status == "failed"
    assert too_wide.error_code == "THEME_OUTPUT_TOO_LARGE"
    err = json.loads(too_wide.content)
    assert "offset" in err["message"].lower() and "limit" in err["message"].lower()


def test_rebase_requires_explicit_css_when_published_css_changed_and_published_section_returns_css(
    tmp_path: Path, isolated_data_dir: Path
) -> None:
    """Round 2 Minor (5): section='published' returns CSS when requested; rebase requires explicit css if published CSS changed."""
    ts, _ = _make_toolset(tmp_path, user_id="user-rebase-css")
    store = ThemeStore(user_themes_root("user-rebase-css"))

    tid = store.create_theme_with_files(_minimal_theme("Base"), css=".old{color:red}")["id"]
    r0 = json.loads(ts.invoke("read_theme", {"theme_id": tid}).content)
    up1 = ts.invoke("update_theme", {"theme_id": tid, "etag": r0["editable_etag"], "theme": _minimal_theme("Agent")})
    assert up1.status == "succeeded"

    # Published CSS changes while agent draft exists (repro r3.py)
    store.replace_theme(
        tid,
        _minimal_theme("Base"),
        expected_etag=store.get_theme(tid)["etag"],
        css=".new{color:green}",
    )

    r1 = json.loads(ts.invoke("read_theme", {"theme_id": tid}).content)
    assert r1["draft_base_stale"] is True

    # section='published' with include_css=True returns the published CSS
    pub_no_css = json.loads(ts.invoke("read_theme", {"theme_id": tid, "section": "published"}).content)
    assert "css" not in pub_no_css
    assert pub_no_css["published_css_sha256"] is not None

    pub_with_css = json.loads(
        ts.invoke("read_theme", {"theme_id": tid, "section": "published", "include_css": True}).content
    )
    assert pub_with_css["css"] == ".new{color:green}"

    # Rebasing WITHOUT explicit css MUST fail with conflict instead of silently reverting published CSS
    bad_rebase = ts.invoke(
        "update_theme",
        {
            "theme_id": tid,
            "etag": r1["editable_etag"],
            "base_etag": r1["published_etag"],
            "theme": _minimal_theme("Agent Rebased"),
        },
    )
    assert bad_rebase.status == "failed"
    assert bad_rebase.error_code == "THEME_CONFLICT"
    assert "css" in bad_rebase.content.lower()

    # Rebasing WITH explicit merged css succeeds and preserves the new CSS on publish
    good_rebase = ts.invoke(
        "update_theme",
        {
            "theme_id": tid,
            "etag": r1["editable_etag"],
            "base_etag": r1["published_etag"],
            "theme": _minimal_theme("Agent Rebased"),
            "css": ".new{color:green}\n.agent{opacity:0.95}",
        },
    )
    assert good_rebase.status == "succeeded", good_rebase.content
    store.publish_draft(tid, expected_draft_etag=good_rebase.payload["theme_proposal"]["etag"])
    assert store.get_css(tid)[0] == ".new{color:green}\n.agent{opacity:0.95}"

    # Also verify: published CSS cleared to "" while draft still had CSS requires explicit css on rebase
    r2 = json.loads(ts.invoke("read_theme", {"theme_id": tid}).content)
    up2 = ts.invoke("update_theme", {"theme_id": tid, "etag": r2["editable_etag"], "theme": _minimal_theme("Agent 2")})
    assert up2.status == "succeeded"
    store.replace_theme(tid, _minimal_theme("Cleared"), expected_etag=store.get_theme(tid)["etag"], css="")
    r3 = json.loads(ts.invoke("read_theme", {"theme_id": tid}).content)
    bad_rebase_2 = ts.invoke(
        "update_theme",
        {
            "theme_id": tid,
            "etag": r3["editable_etag"],
            "base_etag": r3["published_etag"],
            "theme": _minimal_theme("Agent 2 Rebased"),
        },
    )
    assert bad_rebase_2.status == "failed" and bad_rebase_2.error_code == "THEME_CONFLICT"
    good_rebase_2 = ts.invoke(
        "update_theme",
        {
            "theme_id": tid,
            "etag": r3["editable_etag"],
            "base_etag": r3["published_etag"],
            "theme": _minimal_theme("Agent 2 Rebased"),
            "css": "",
        },
    )
    assert good_rebase_2.status == "succeeded", good_rebase_2.content
    store.publish_draft(tid, expected_draft_etag=good_rebase_2.payload["theme_proposal"]["etag"])
    assert store.get_css(tid)[0] == ""
