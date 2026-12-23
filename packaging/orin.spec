# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for the self-contained Orin launcher.

Build with ``python -m PyInstaller packaging/orin.spec --noconfirm`` after
building ``frontend/dist``. The resulting one-directory runtime contains no
Python/Node/Docker requirement on the target machine.

Chromium is deliberately *not* bundled: it is the largest part of a release and
most people never use the agent's browser. The Playwright driver is bundled
instead, and downloads Chromium on demand into the per-user cache (see
``agentos.browser.engine`` and ``orin browser install``).
"""
import importlib.util
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

if str(SPECPATH) not in sys.path:
    sys.path.insert(0, str(SPECPATH))
from ripgrep_spec import resolve_ripgrep_binary

ROOT = Path(SPECPATH).parent
WEB = ROOT / "frontend" / "dist"
PLAYWRIGHT_DRIVER = Path(importlib.util.find_spec("playwright").origin).parent / "driver"

if not (WEB / "index.html").is_file():
    raise SystemExit("frontend/dist is missing; run npm --prefix frontend run build first")
if not (PLAYWRIGHT_DRIVER / "package").is_dir():
    raise SystemExit("The Playwright driver is missing; run uv sync before packaging")

datas = collect_data_files("agentos")
datas += copy_metadata("agentos")
datas += [
    (str(WEB), "web"),
    (str(PLAYWRIGHT_DRIVER), "playwright/driver"),
    (str(ROOT / "src" / "agentos" / "persistence" / "postgres" / "migrations"), "agentos/persistence/postgres/migrations"),
    # Voice engine workers run as plain scripts inside their own isolated
    # environments (see agentos.live_voice.local_runtime), so they ship as files.
    (str(ROOT / "src" / "agentos" / "live_voice" / "workers"), "agentos/live_voice/workers"),
    # Orin PC provisioning scripts, wsl.conf, agent, Chromium wrapper, VS Code extension, and XFCE defaults.
    (str(ROOT / "src" / "agentos" / "orin_pc" / "assets"), "agentos/orin_pc/assets"),
    # Theme contract JSON files (schema, tokens, parts) loaded at runtime by themes models & css_filter.
    (str(ROOT / "src" / "agentos" / "themes" / "contract"), "agentos/themes/contract"),
    # Example themes of the gallery (theme.json, images, fonts and their licenses).
    (str(ROOT / "src" / "agentos" / "themes" / "presets"), "agentos/themes/presets"),
]
binaries = collect_dynamic_libs("pypdfium2")
# ripgrep for Grep: required in packaged builds (see packaging/vendor/ripgrep/README.md).
binaries += resolve_ripgrep_binary(ROOT)

a = Analysis(
    [str(ROOT / "packaging" / "frozen_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    excludes=["tkinter", "_tkinter", "Tkinter", "tcl", "tk"],
    hiddenimports=[
        "orjson",
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
        "websockets", "websockets.asyncio", "websockets.asyncio.client",
        *collect_submodules("websockets"),
        # tinycss2 is lazy-imported by agentos.themes.css_filter and depends on webencodings.
        "tinycss2", *collect_submodules("tinycss2"),
        "webencodings", *collect_submodules("webencodings"),
        # Child services are imported from their string entrypoints only after
        # the frozen launcher re-executes itself.
        "agentos.api.asgi", "agentos.workers.publisher", "agentos.workers.scheduler",
        # Several agentos modules are loaded through importlib.import_module
        # (e.g. persistence.postgres.memory_promotion), which PyInstaller cannot
        # detect. Bundle the whole package so frozen services never miss one.
        *collect_submodules("agentos"),
    ],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="orin", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="runtime")
