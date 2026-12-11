"""Unit tests for orin-pc-agent parsers, terminal cleaning, path denials, snapshot trimming, and VSIX build."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

import pytest

ASSETS_DIR = Path(__file__).resolve().parents[3] / "src" / "agentos" / "orin_pc" / "assets"
AGENT_PATH = ASSETS_DIR / "orin-pc-agent"
VSCODE_EXT_DIR = ASSETS_DIR / "vscode-extension"


def _load_agent_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader = importlib.machinery.SourceFileLoader("orin_pc_agent_ctx_mod", str(AGENT_PATH))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = prev


@pytest.fixture(scope="module")
def agent():
    return _load_agent_module()


def test_clean_terminal_output_strips_ansi_and_cr_overwrites(agent):
    raw = (
        "Script started on 2026-12-10 16:00:00-03:00 [TERM=\"xterm-256color\"]\r\n"
        "\x1b]0;orin@orin-pc: ~/proj\x07"
        "\x1b[32morin@orin-pc\x1b[0m:$ python3 app.py\r\n"
        "Downloading 10%\rDownloading 50%\rDownloading 100%\r\n"
        "abx\x08c\r\n"
        "\x1b[1;31mNameError: name 'c' is not defined\x1b[0m\r\n"
        "Script done on 2026-12-10 16:01:00-03:00\r\n"
    )
    cleaned = agent.clean_terminal_output(raw)
    assert cleaned.splitlines() == [
        "orin@orin-pc:$ python3 app.py",
        "Downloading 100%",
        "abc",
        "NameError: name 'c' is not defined",
    ]


def test_terminal_tail_picks_newest_log_and_limits_lines(agent, tmp_path: Path):
    term_dir = tmp_path / ".orin-pc" / "term"
    term_dir.mkdir(parents=True)

    old_log = term_dir / "1000-1.log"
    new_log = term_dir / "2000-2.log"
    old_log.write_text("old line\n", encoding="utf-8")
    new_log.write_text(
        "\x1b[33mline1\x1b[0m\r\nprogress 10%\rline2\r\nline3\r\nline4\r\n",
        encoding="utf-8",
    )
    now = time.time()
    os.utime(old_log, (now - 100, now - 100))
    os.utime(new_log, (now, now))

    res = agent.op_terminal_tail({"lines": 2}, home_dir=str(tmp_path))
    assert res["log"] == str(new_log)
    assert res["text"] == "line3\nline4"
    assert res["updated_at"] is not None

    empty_res = agent.op_terminal_tail({"lines": 10}, home_dir=str(tmp_path / "missing"))
    assert empty_res == {"log": None, "text": "", "updated_at": None}


@pytest.mark.parametrize(
    "rel_target",
    [
        ".config/chromium-orin",
        ".config/chromium-orin/Default/Cookies",
        ".ssh",
        ".ssh/id_ed25519",
        ".gnupg/private-keys-v1.d/key",
        ".local/share/keyrings/login.keyring",
        ".orin-pc/run/vnc.sock",
        ".orin-pc/run/cdp.sock",
        ".config/Code/User/globalStorage/state.vscdb",
    ],
)
def test_denied_home_paths_rejected_by_read_and_list(agent, tmp_path: Path, rel_target: str):
    target = tmp_path / rel_target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("secret", encoding="utf-8") if "." in target.name else target.mkdir(exist_ok=True)

    denied, _real = agent.is_denied_path(str(target), home_dir=str(tmp_path))
    assert denied is True

    with pytest.raises(agent.AgentError) as exc_read:
        agent.op_read_file({"path": str(target)}, home_dir=str(tmp_path))
    assert exc_read.value.code == "denied"

    with pytest.raises(agent.AgentError) as exc_list:
        agent.op_list_dir({"path": str(target)}, home_dir=str(tmp_path))
    assert exc_list.value.code == "denied"


@pytest.mark.parametrize("sys_path", ["/proc", "/proc/1/environ", "/sys/kernel", "/dev/null"])
def test_denied_system_paths(agent, tmp_path: Path, sys_path: str):
    denied, _real = agent.is_denied_path(sys_path, home_dir=str(tmp_path))
    assert denied is True


def test_read_file_and_list_dir_allowed_and_edge_cases(agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    sample = proj / "app.py"
    sample.write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
    bin_file = proj / "data.bin"
    bin_file.write_bytes(b"\x00\x01\x02\x03")

    res = agent.op_read_file({"path": str(sample), "offset": 2, "limit": 2}, home_dir=str(tmp_path))
    assert res["text"] == "line2\nline3"
    assert res["start_line"] == 2
    assert res["end_line"] == 3
    assert res["total_lines"] == 5
    assert res["truncated"] is True

    with pytest.raises(agent.AgentError) as exc_bin:
        agent.op_read_file({"path": str(bin_file)}, home_dir=str(tmp_path))
    assert exc_bin.value.code == "binary_file"

    with pytest.raises(agent.AgentError) as exc_dir:
        agent.op_read_file({"path": str(proj)}, home_dir=str(tmp_path))
    assert exc_dir.value.code == "is_directory"

    with pytest.raises(agent.AgentError) as exc_nf:
        agent.op_read_file({"path": str(proj / "missing.py")}, home_dir=str(tmp_path))
    assert exc_nf.value.code == "not_found"

    monkeypatch.setattr(agent, "HARD_MAX_FILE_BYTES", 5)
    with pytest.raises(agent.AgentError) as exc_big:
        agent.op_read_file({"path": str(sample)}, home_dir=str(tmp_path))
    assert exc_big.value.code == "too_large"

    listed = agent.op_list_dir({"path": str(proj), "max_entries": 1}, home_dir=str(tmp_path))
    assert len(listed["entries"]) == 1
    assert listed["entries"][0]["name"] == "app.py"
    assert listed["entries"][0]["type"] == "file"
    assert listed["truncated"] is True


def test_trim_snapshot_respects_contract_priority_order(agent):
    def make_snap():
        return {
            "selection": "S" * 100,
            "browser": {"url": "https://example.com", "title": "Ex", "selection": "", "text": "B" * 500},
            "editor": {"file": "/home/orin/a.py", "selection": "", "visible_text": "E" * 500},
            "terminal": {"log": "/home/orin/.orin-pc/term/1.log", "tail": "OLD_" + ("T" * 490) + "_LATEST"},
        }

    # Total = 100 + 500 + 500 + 501 = 1601
    # Budget 1300 -> only browser.text should be trimmed (by 301 chars)
    s1 = agent.trim_snapshot(make_snap(), 1300)
    assert len(s1["browser"]["text"]) == 199
    assert len(s1["editor"]["visible_text"]) == 500
    assert len(s1["terminal"]["tail"]) == 501
    assert len(s1["selection"]) == 100

    # Budget 800 -> browser.text emptied (500), editor.visible_text trimmed by 301, terminal untouched
    s2 = agent.trim_snapshot(make_snap(), 800)
    assert s2["browser"]["text"] == ""
    assert len(s2["editor"]["visible_text"]) == 199
    assert len(s2["terminal"]["tail"]) == 501

    # Budget 300 -> browser.text emptied, editor.visible_text emptied, terminal.tail keeps the END (latest lines)
    s3 = agent.trim_snapshot(make_snap(), 300)
    assert s3["browser"]["text"] == ""
    assert s3["editor"]["visible_text"] == ""
    assert len(s3["terminal"]["tail"]) == 200
    assert s3["terminal"]["tail"].endswith("_LATEST")
    assert not s3["terminal"]["tail"].startswith("OLD_")


def test_parse_wmctrl_and_xdotool_and_xprop(agent):
    wmctrl_out = (
        "0x00a00003 -1 120  xfce4-panel.Xfce4-panel  orin-pc xfce4-panel\n"
        "0x00c00010 -1 140  xfdesktop.Xfdesktop      orin-pc Desktop\n"
        "0x01e00004  0 512  code.Code                orin-pc app.py - proj - Visual Studio Code\n"
        "0x02400007  0 780  chromium.Chromium        orin-pc Example Domain - Chromium\n"
    )
    windows = agent.parse_wmctrl_windows(wmctrl_out, active_id="31457284")  # 0x01e00004
    assert len(windows) == 2
    assert windows[0] == {
        "id": "0x01e00004",
        "title": "app.py - proj - Visual Studio Code",
        "app": "code",
        "active": True,
        "pid": 512,
    }
    assert windows[1]["id"] == "0x02400007"
    assert windows[1]["app"] == "chromium"
    assert windows[1]["active"] is False

    mouse = agent.parse_xdotool_mouse("X=812\nY=430\nSCREEN=0\nWINDOW=31457284\n")
    assert mouse == {"x": 812, "y": 430}

    assert agent.parse_xprop_wm_class('WM_CLASS(STRING) = "code", "Code"') == "code"
    assert agent.parse_xrandr_geometry("Screen 0: minimum 32 x 32, current 1920 x 1080, maximum 32768 x 32768") == (
        1920,
        1080,
    )


def test_snapshot_never_reads_clipboard_and_ignores_stale_vscode(
    agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    state_dir = tmp_path / ".orin-pc" / "state"
    state_dir.mkdir(parents=True)
    stale_vscode = state_dir / "vscode.json"
    stale_vscode.write_text(json.dumps({"file": "/home/orin/old.py"}), encoding="utf-8")
    old_ts = time.time() - 900
    os.utime(stale_vscode, (old_ts, old_ts))

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *, env=None, timeout=5.0):
        recorded_cmds.append(list(cmd))
        if cmd[:2] == ["xrandr", "--current"]:
            return subprocess.CompletedProcess(cmd, 0, b"Screen 0: current 1600 x 900\n", b"")
        if cmd[:2] == ["xdotool", "getactivewindow"]:
            return subprocess.CompletedProcess(cmd, 0, b"31457284\n", b"")
        if cmd[:2] == ["xdotool", "getwindowname"]:
            return subprocess.CompletedProcess(cmd, 0, b"Terminal\n", b"")
        if cmd[:2] == ["xdotool", "getwindowpid"]:
            return subprocess.CompletedProcess(cmd, 0, b"444\n", b"")
        if cmd[:1] == ["xprop"]:
            return subprocess.CompletedProcess(cmd, 0, b'WM_CLASS(STRING) = "xfce4-terminal", "Xfce4-terminal"\n', b"")
        if cmd[:2] == ["wmctrl", "-lpx"]:
            return subprocess.CompletedProcess(
                cmd, 0, b"0x01e00004  0 444 xfce4-terminal.Xfce4-terminal orin-pc Terminal\n", b""
            )
        if cmd[:2] == ["xdotool", "getmouselocation"]:
            return subprocess.CompletedProcess(cmd, 0, b"X=100\nY=200\n", b"")
        if cmd[:1] == ["xclip"]:
            assert cmd == ["xclip", "-o", "-selection", "primary"]
            return subprocess.CompletedProcess(cmd, 0, b"selected text", b"")
        return subprocess.CompletedProcess(cmd, 1, b"", b"")

    monkeypatch.setattr(agent, "_run_cmd", fake_run)
    monkeypatch.setattr(agent, "_pgrep_exact", lambda _name: [])

    snap = agent.op_snapshot({"max_chars": 6000}, home_dir=str(tmp_path))
    assert snap["screen"] == {"width": 1600, "height": 900}
    assert snap["active_window"] == {"id": "0x01e00004", "title": "Terminal", "app": "xfce4-terminal", "pid": 444}
    assert snap["selection"] == "selected text"
    assert snap["editor"] is None  # stale (> 10 minutes)
    assert snap["terminal"] is None
    assert snap["browser"] is None
    assert all("clipboard" not in " ".join(c).lower() for c in recorded_cmds)


def test_build_vsix_produces_valid_package_and_assets_are_lf(agent, tmp_path: Path):
    out_vsix = tmp_path / "orin-pc-context.vsix"
    built = agent.build_vsix(VSCODE_EXT_DIR, out_vsix)
    assert Path(built).is_file()

    with zipfile.ZipFile(out_vsix, "r") as zf:
        names = set(zf.namelist())
        assert "[Content_Types].xml" in names
        assert "extension.vsixmanifest" in names
        assert "extension/package.json" in names
        assert "extension/extension.js" in names

        ct_root = ET.fromstring(zf.read("[Content_Types].xml"))
        assert ct_root.tag.endswith("Types")

        mf_root = ET.fromstring(zf.read("extension.vsixmanifest"))
        ns = {"vsx": "http://schemas.microsoft.com/developer/vsx-schema/2011"}
        ident = mf_root.find(".//vsx:Identity", ns)
        assert ident is not None
        assert ident.attrib["Id"] == "orin-pc-context"
        assert ident.attrib["Publisher"] == "orin"
        assert ident.attrib["Version"] == "0.1.0"

        pkg = json.loads(zf.read("extension/package.json").decode("utf-8"))
        assert pkg["activationEvents"] == ["onStartupFinished"]
        assert pkg["main"] == "./extension.js"

    # Contract: all Linux assets must use LF line endings.
    for path in sorted(ASSETS_DIR.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            raw = path.read_bytes()
            assert b"\r\n" not in raw, f"CRLF found in asset {path}"


@pytest.mark.parametrize(
    "rel_target",
    [
        ".netrc",
        ".git-credentials",
        ".aws/credentials",
        ".config/gh/hosts.yml",
        ".bash_history",
        ".config/chromium/Default/Cookies",
        ".config/Code/User/settings.json",
        ".orin-pc/term/1700000000-42.log",
        ".vscode/extensions/ext.json",
        ".config/proj/.vscode/settings.json",
        "proj/.env",
        "proj/.env.local",
        "proj/.git/config",
        "proj/.vscode/.secret",
        "proj/.gitignore/nested.txt",
    ],
)
def test_a3_hidden_home_components_denied_outside_allowlist(agent, tmp_path: Path, rel_target: str):
    target = tmp_path / rel_target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("secret", encoding="utf-8")

    denied, _real = agent.is_denied_path(str(target), home_dir=str(tmp_path))
    assert denied is True, rel_target

    with pytest.raises(agent.AgentError) as exc_read:
        agent.op_read_file({"path": str(target)}, home_dir=str(tmp_path))
    assert exc_read.value.code == "denied"

    with pytest.raises(agent.AgentError) as exc_list:
        agent.op_list_dir({"path": str(target)}, home_dir=str(tmp_path))
    assert exc_list.value.code == "denied"


@pytest.mark.parametrize(
    "rel_target",
    [
        "proj/.gitignore",
        "proj/.env.example",
        "proj/.editorconfig",
        "proj/.prettierrc",
        "proj/.prettierrc.json",
        "proj/.eslintrc.cjs",
        "proj/.vscode/settings.json",
        "work/app/.vscode/tasks.json",
    ],
)
def test_a3_project_dotfile_allowlist_permitted(agent, tmp_path: Path, rel_target: str):
    target = tmp_path / rel_target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("ok=1\n", encoding="utf-8")

    denied, _real = agent.is_denied_path(str(target), home_dir=str(tmp_path))
    assert denied is False, rel_target

    res = agent.op_read_file({"path": str(target)}, home_dir=str(tmp_path))
    assert "ok=1" in res["text"]

    # Listing project .vscode directory and $HOME itself remain allowed.
    if ".vscode" in rel_target:
        listed = agent.op_list_dir({"path": str(target.parent)}, home_dir=str(tmp_path))
        assert any(entry["name"] == target.name for entry in listed["entries"])


def test_a3_home_root_list_dir_still_allowed(agent, tmp_path: Path):
    (tmp_path / "proj").mkdir()
    listed = agent.op_list_dir({"path": "~"}, home_dir=str(tmp_path))
    assert any(entry["name"] == "proj" for entry in listed["entries"])


def test_m4_select_active_browser_target_prefers_visible_focused_and_window_title(agent):
    t1 = {"targetId": "t1", "title": "Background Mail", "url": "https://mail.example"}
    t2 = {"targetId": "t2", "title": "Orin Docs", "url": "https://docs.example"}
    t3 = {"targetId": "t3", "title": "Second Window", "url": "https://other.example"}

    # Visible + focused tab wins even when it is NOT the first in the list.
    probes = [
        {"target": t1, "visibility_state": "hidden", "has_focus": False, "title": "Background Mail", "url": t1["url"]},
        {"target": t2, "visibility_state": "visible", "has_focus": True, "title": "Orin Docs", "url": t2["url"]},
    ]
    picked = agent.select_active_browser_target(probes)
    assert picked is not None
    assert picked["target"]["targetId"] == "t2"

    # Single visible tab wins even without focus (e.g. user is focused in VS Code next to Chromium).
    probes_unfocused = [
        {"target": t1, "visibility_state": "hidden", "has_focus": False, "title": "Background Mail", "url": t1["url"]},
        {"target": t2, "visibility_state": "visible", "has_focus": False, "title": "Orin Docs", "url": t2["url"]},
    ]
    picked_visible = agent.select_active_browser_target(probes_unfocused)
    assert picked_visible is not None
    assert picked_visible["target"]["targetId"] == "t2"

    # Tie between two visible tabs (two Chromium windows): active Chromium window title breaks the tie.
    probes_tie = [
        {"target": t2, "visibility_state": "visible", "has_focus": False, "title": "Orin Docs", "url": t2["url"]},
        {"target": t3, "visibility_state": "visible", "has_focus": False, "title": "Second Window", "url": t3["url"]},
    ]
    picked_tie = agent.select_active_browser_target(probes_tie, active_window_title="Second Window - Chromium")
    assert picked_tie is not None
    assert picked_tie["target"]["targetId"] == "t3"

    # B8: Multiple visible tabs with no matching window title -> prefer the one with hasFocus().
    probes_multi_visible_one_focus = [
        {"target": t2, "visibility_state": "visible", "has_focus": False, "title": "Orin Docs", "url": t2["url"]},
        {"target": t3, "visibility_state": "visible", "has_focus": True, "title": "Second Window", "url": t3["url"]},
    ]
    picked_focus = agent.select_active_browser_target(
        probes_multi_visible_one_focus,
        active_window_title="Unrelated - Chromium",
    )
    assert picked_focus is not None
    assert picked_focus["target"]["targetId"] == "t3"

    # B8: Multiple visible tabs, no window title match, and still tied (none focused) -> None, NOT candidates[0].
    assert agent.select_active_browser_target(probes_tie, active_window_title=None) is None
    assert agent.select_active_browser_target(probes_tie, active_window_title="Unrelated - Chromium") is None

    # B8: Multiple visible tabs both reporting has_focus=True and no window title match -> None.
    probes_both_focused = [
        {"target": t2, "visibility_state": "visible", "has_focus": True, "title": "Orin Docs", "url": t2["url"]},
        {"target": t3, "visibility_state": "visible", "has_focus": True, "title": "Second Window", "url": t3["url"]},
    ]
    assert agent.select_active_browser_target(probes_both_focused, active_window_title="Unrelated - Chromium") is None

    # Multiple hidden tabs with no window title match: never arbitrarily pick the first tab.
    probes_all_hidden = [
        {"target": t1, "visibility_state": "hidden", "has_focus": False, "title": "Background Mail", "url": t1["url"]},
        {"target": t2, "visibility_state": "hidden", "has_focus": False, "title": "Orin Docs", "url": t2["url"]},
    ]
    assert agent.select_active_browser_target(probes_all_hidden, active_window_title=None) is None
    # If the minimized Chromium window title matches one hidden tab, select that one.
    picked_min = agent.select_active_browser_target(probes_all_hidden, active_window_title="Orin Docs - Chromium")
    assert picked_min is not None
    assert picked_min["target"]["targetId"] == "t2"


def test_assets_hardening_invariants():
    provision_sh = (ASSETS_DIR / "provision.sh").read_text(encoding="utf-8")
    assert "mktemp -d /tmp/orin-pc-vsix." in provision_sh
    assert "/tmp/orin-pc-context.vsix" not in provision_sh
    assert "/opt/orin-pc/PROVISION_VERSION" not in provision_sh
    assert "ORIN_PC_HEARTBEAT" in provision_sh
    # cleanup runs on EXIT; INT/TERM must end the script (a plain handler lets POSIX sh keep going without heartbeat).
    assert "trap cleanup EXIT" in provision_sh
    assert "trap 'exit 130' INT" in provision_sh
    assert "trap 'exit 143' TERM" in provision_sh
    assert "Acquire::http::Timeout" in provision_sh
    assert "--max-time" in provision_sh

    terminal_log_sh = (ASSETS_DIR / "terminal-log.sh").read_text(encoding="utf-8")
    assert "2097152" in terminal_log_sh
    assert "_orin_max_prev=19" in terminal_log_sh

    extension_js = (VSCODE_EXT_DIR / "extension.js").read_text(encoding="utf-8")
    assert "unlinkSync" in extension_js

    chromium_py = (ASSETS_DIR / "orin-pc-chromium").read_text(encoding="utf-8")
    assert "_client_gen" in chromium_py
    assert "_pending_ids" in chromium_py
