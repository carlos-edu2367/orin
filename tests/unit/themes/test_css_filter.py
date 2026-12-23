"""Unit tests for the custom-theme free CSS allowlist filter (Spec Sections 9 & 10)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from agentos.themes.css_filter import (
    APP_MAX_PART_SPECIFICITY,
    CUSTOM_THEME_ATTR_REPEATS,
    MAX_CSS_RULES,
    CssFilterResult,
    filter_theme_css,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PARTS_PATH = REPO_ROOT / "src" / "agentos" / "themes" / "contract" / "parts.json"
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"

VALID_SHA = "a" * 64
VALID_SHA_2 = "b" * 64
THEME_ID = "thm_0123456789abcdef"


def _split_selectors(tokens: list[Any]) -> list[list[Any]]:
    out: list[list[Any]] = []
    cur: list[Any] = []
    for tok in tokens:
        if tok.type == "literal" and tok.value == ",":
            if cur:
                out.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        out.append(cur)
    return out


def _calc_specificity(tokens: list[Any]) -> tuple[int, int, int]:
    a = b = c = 0
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.type == "hash":
            a += 1
        elif tok.type == "[] block":
            b += 1
        elif tok.type == "literal" and tok.value == ".":
            if i + 1 < n and tokens[i + 1].type == "ident":
                b += 1
                i += 1
        elif tok.type == "literal" and tok.value == ":":
            if i + 1 < n and tokens[i + 1].type == "literal" and tokens[i + 1].value == ":":
                if i + 2 < n and tokens[i + 2].type in ("ident", "function"):
                    c += 1
                    i += 2
            elif i + 1 < n and tokens[i + 1].type == "ident":
                if tokens[i + 1].lower_value in ("before", "after", "first-line", "first-letter"):
                    c += 1
                else:
                    b += 1
                i += 1
            elif i + 1 < n and tokens[i + 1].type == "function":
                fn = tokens[i + 1]
                if fn.lower_name in ("is", "not", "has"):
                    subs = [_calc_specificity(s) for s in _split_selectors(fn.arguments) if s]
                    if subs:
                        ma, mb, mc = max(subs)
                        a += ma
                        b += mb
                        c += mc
                elif fn.lower_name != "where":
                    b += 1
                i += 1
        elif tok.type == "ident":
            c += 1
        i += 1
    return (a, b, c)


def test_tinycss2_is_lazy_imported() -> None:
    code = (
        "import json, sys\n"
        "import agentos.themes.css_filter\n"
        "import agentos.api.theme_routes\n"
        "print(json.dumps([m for m in ('tinycss2', 'webencodings') if m in sys.modules]))\n"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True)
    assert json.loads(out.strip()) == []


def test_empty_input_produces_empty_output() -> None:
    res = filter_theme_css("", THEME_ID)
    assert isinstance(res, CssFilterResult)
    assert res.ok is True
    assert res.css == ""
    assert res.css_sha256 is None
    assert res.affected_parts == ()
    assert res.removed == ()
    assert res.referenced_assets == ()
    assert res.totals.rules_in == 0
    assert res.totals.rules_out == 0


def test_basic_part_translation_and_protected_exclusion() -> None:
    css = "orin-button:hover { color: #ff00aa; border-radius: 12px; padding: 6px 12px; }"
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert res.affected_parts == ("button",)
    assert res.removed == ()
    assert res.totals.rules_in == 1
    assert res.totals.rules_out == 1
    assert res.totals.declarations_out == 3
    assert res.css_sha256 is not None and len(res.css_sha256) == 64

    # Must translate to internal selectors, exclude protected surfaces and danger/selected/disabled variants
    assert ".button" in res.css
    assert "[data-orin-protected]" in res.css
    assert "[data-orin-protected] *" in res.css
    assert ".button--danger" in res.css
    assert ".is-active" in res.css
    assert ':disabled' in res.css
    assert ":hover" in res.css
    assert "border-radius: 12px" in res.css
    assert "padding: 6px 12px" in res.css
    # Must repeat [data-custom-theme] enough times to beat (0, 6, 1)
    assert ("[data-custom-theme]" * CUSTOM_THEME_ATTR_REPEATS) in res.css


def test_disabled_pseudo_allows_disabled_state_but_keeps_danger_and_protected_excluded() -> None:
    css = "orin-button:disabled { color: #888888; }"
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert res.totals.rules_out == 1
    first_rule_selector = res.css.split("{", 1)[0]
    # :disabled is NOT inside the :not(...) exclusion when explicitly targeted
    not_clause = first_rule_selector.split(":not(", 1)[1]
    assert ":disabled" not in not_clause.split(")", 1)[0]
    assert ".button--danger" in first_rule_selector
    assert "[data-orin-protected]" in first_rule_selector
    assert first_rule_selector.rstrip().endswith(":disabled")


def test_descendant_between_parts_and_pseudo_elements() -> None:
    css = """
    orin-card orin-button:active { background-color: rgb(10, 20, 30); }
    orin-bubble-user::before { content: ""; border-style: solid; border-color: #112233; }
    """
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert res.removed == ()
    assert set(res.affected_parts) == {"card", "button", "bubble-user"}
    assert res.totals.rules_out == 2
    assert 'content: ""' in res.css
    assert "::before" in res.css


def test_all_18_contract_parts_are_recognized() -> None:
    parts = json.loads(PARTS_PATH.read_text(encoding="utf-8"))["parts"]
    css = "\n".join(f"orin-{name} {{ color: #abcdef; }}" for name in parts)
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert res.removed == ()
    assert set(res.affected_parts) == set(parts.keys())
    assert res.totals.rules_out == len(parts)


def test_specificity_beats_measured_app_maximum_from_real_frontend_css() -> None:
    import tinycss2

    parts_data = json.loads(PARTS_PATH.read_text(encoding="utf-8"))
    part_classes = {
        sel[1:]
        for p in parts_data["parts"].values()
        for sel in list(p["selectors"])
        + [s for v in p.get("variants", {}).values() for s in v["selectors"]]
        if sel.startswith(".")
    }

    def _classes_in(toks: list[Any]) -> set[str]:
        found: set[str] = set()
        for j, tok in enumerate(toks):
            if tok.type == "literal" and tok.value == "." and j + 1 < len(toks) and toks[j + 1].type == "ident":
                found.add(toks[j + 1].value)
            elif tok.type == "function" and tok.lower_name in ("is", "where"):
                found |= _classes_in(tok.arguments)
        return found

    def _targets_part(sel_tokens: list[Any]) -> bool:
        groups: list[list[Any]] = [[]]
        for tok in sel_tokens:
            if tok.type == "whitespace" or (tok.type == "literal" and tok.value in (">", "+", "~")):
                if groups[-1]:
                    groups.append([])
            else:
                groups[-1].append(tok)
        groups = [g for g in groups if g]
        if not groups:
            return False
        return bool(_classes_in(groups[-1]) & part_classes)

    max_app_spec = (0, 0, 0)
    max_source = ""

    def _walk(rules: list[Any], rel: str) -> None:
        nonlocal max_app_spec, max_source
        for rule in rules:
            if rule.type == "qualified-rule":
                for sel in _split_selectors(rule.prelude):
                    if _targets_part(sel):
                        spec = _calc_specificity(sel)
                        if spec > max_app_spec:
                            max_app_spec = spec
                            max_source = f"{rel}:{rule.source_line}"
            elif (
                rule.type == "at-rule"
                and rule.content is not None
                and rule.lower_at_keyword in ("media", "supports", "layer", "container")
            ):
                nested = tinycss2.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True)
                _walk(nested, rel)

    for css_file in sorted(FRONTEND_SRC.rglob("*.css")):
        rel = css_file.relative_to(FRONTEND_SRC).as_posix()
        parsed = tinycss2.parse_stylesheet(
            css_file.read_text(encoding="utf-8"),
            skip_comments=True,
            skip_whitespace=True,
        )
        _walk(parsed, rel)

    assert max_app_spec >= (0, 6, 1), f"Expected at least (0,6,1), got {max_app_spec}"
    assert max_app_spec <= APP_MAX_PART_SPECIFICITY, (
        f"App CSS specificity grew to {max_app_spec} at {max_source}; "
        f"bump APP_MAX_PART_SPECIFICITY and CUSTOM_THEME_ATTR_REPEATS in css_filter.py"
    )

    res = filter_theme_css("orin-bubble-user { color: #ffffff; }", THEME_ID)
    out_rules = tinycss2.parse_stylesheet(res.css, skip_comments=True, skip_whitespace=True)
    first_rule = next(r for r in out_rules if r.type == "qualified-rule")
    translated_spec = _calc_specificity(_split_selectors(first_rule.prelude)[0])
    assert translated_spec > max_app_spec, f"{translated_spec} must exceed {max_app_spec}"


def test_fixed_final_guards_restore_focus_visible_and_enhanced_contrast() -> None:
    import tinycss2

    res = filter_theme_css(
        "orin-button:focus-visible { color: #ff0000; }\n"
        "orin-tool-card { background-color: #ff00ff; border-color: #00ff00; }",
        THEME_ID,
    )
    assert res.ok is True
    rules = tinycss2.parse_stylesheet(res.css, skip_comments=True, skip_whitespace=True)
    qrules = [r for r in rules if r.type == "qualified-rule"]
    user_specs = [
        _calc_specificity(sel)
        for r in qrules[:2]
        for sel in _split_selectors(r.prelude)
    ]
    max_user_spec = max(user_specs)

    focus_rules = [
        r for r in qrules[2:] if ":focus-visible" in tinycss2.serialize(r.prelude)
    ]
    contrast_rules = [
        r for r in qrules[2:] if 'data-chat-contrast="enhanced"' in tinycss2.serialize(r.prelude)
    ]
    assert focus_rules, "Missing fixed final :focus-visible guard rule"
    assert contrast_rules, "Missing fixed final data-chat-contrast=enhanced guard rule"

    for guard in focus_rules + contrast_rules:
        for sel in _split_selectors(guard.prelude):
            assert _calc_specificity(sel) > max_user_spec

    focus_body = " ".join(tinycss2.serialize(r.content) for r in focus_rules)
    assert "outline:" in focus_body
    contrast_body = " ".join(tinycss2.serialize(r.content) for r in contrast_rules)
    assert "--orin-surface-0" in contrast_body
    assert ".code-tool-call-block" in " ".join(tinycss2.serialize(r.prelude) for r in contrast_rules)


def test_keyframes_rewritten_min_duration_1s_and_reduced_motion_guards() -> None:
    css = """
    @keyframes glowPulse {
      0% { color: #ffffff; box-shadow: 0 0 4px #7c5cff; }
      100% { color: #dddddd; border-color: #7c5cff; background-color: #111122; }
    }
    orin-button { animation: glowPulse 2s ease-in-out infinite; transition: color 0.3s ease; }
    """
    res = filter_theme_css(css, THEME_ID, etag="etag1234")
    assert res.ok is True
    assert res.removed == ()
    assert res.totals.keyframes_in == 1
    assert res.totals.keyframes_out == 1
    assert "@keyframes glowPulse" not in res.css
    assert "@keyframes orin-kf-" in res.css
    assert "animation: orin-kf-" in res.css
    assert "2s" in res.css
    assert "prefers-reduced-motion: reduce" in res.css
    assert 'data-reduce-motion="true"' in res.css
    assert "body.reduce-motion" in res.css
    assert "animation: none" in res.css


def test_asset_url_rewriting_and_kind_validation() -> None:
    css = f"""
    orin-card {{
      background-image: url("asset:{VALID_SHA}"), linear-gradient(90deg, #111111, #222222);
      background-size: cover, auto;
      background-position: center 50%, 0 0;
      background-repeat: no-repeat, repeat;
      border-image: url("asset:{VALID_SHA}") 12 / 4px / 0 stretch;
    }}
    """
    assets_map = {
        VALID_SHA: {"name": f"{VALID_SHA}.png", "kind": "image", "bytes": 100},
        VALID_SHA_2: {"name": f"{VALID_SHA_2}.woff2", "kind": "font", "bytes": 200},
    }
    res = filter_theme_css(css, THEME_ID, assets=assets_map)
    assert res.ok is True
    assert res.removed == ()
    assert res.referenced_assets == (VALID_SHA,)
    assert f'url("/v1/themes/{THEME_ID}/assets/{VALID_SHA}.png")' in res.css
    assert f"asset:{VALID_SHA}" not in res.css

    # Font asset or missing asset must be rejected when assets map is provided
    bad_css = (
        f'orin-card {{ background-image: url("asset:{VALID_SHA_2}"); }}\n'
        f'orin-button {{ background-image: url("asset:{"c" * 64}"); }}'
    )
    bad_res = filter_theme_css(bad_css, THEME_ID, assets=assets_map)
    assert bad_res.totals.declarations_out == 0
    assert len(bad_res.removed) == 2
    assert bad_res.referenced_assets == ()


def test_allowed_value_ranges_and_shorthands() -> None:
    css = """
    orin-card {
      color: oklch(0.8 0.15 260);
      background: #101218;
      border: 4px dashed rgba(255, 255, 255, 0.4);
      border-radius: 16px 8px;
      box-shadow: 2px 4px 10px 4px #000000, inset 0 2px 6px rgba(255, 255, 255, 0.2);
      padding: 8px 16px 24px 0;
      font-weight: 600;
      font-style: italic;
      text-transform: uppercase;
      text-shadow: 1px 2px 4px #000000;
      letter-spacing: 0.05em;
    }
    """
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert res.removed == ()
    assert res.totals.declarations_out == 11
    assert MAX_CSS_RULES == 500
