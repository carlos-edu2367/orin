"""Property-based / fuzzing tests for agentos.themes.css_filter.

Generates randomized hostile and mixed CSS inputs, parses the FILTERED OUTPUT
back with tinycss2, proves that every emitted user rule/keyframe strictly obeys
the allowlist, and proves that re-filtering the output never opens anything.
"""

from __future__ import annotations

import random
import re
from typing import Any

from agentos.themes.css_filter import (
    ALLOWED_KEYFRAME_PROPERTIES,
    ALLOWED_PROPERTIES,
    CUSTOM_THEME_ATTR_REPEATS,
    FIXED_GUARD_MARKER,
    filter_theme_css,
)

THEME_ID = "thm_fuzz0000000001"
VALID_SHA = "0123456789abcdef" * 4
SAFE_ASSET_URL_RE = re.compile(
    rf"^/v1/themes/{re.escape(THEME_ID)}/assets/[0-9a-f]{{64}}\.(?:webp|png)\Z"
)
FORBIDDEN_FUNCTIONS = frozenset(
    {
        "var",
        "calc",
        "min",
        "max",
        "clamp",
        "env",
        "attr",
        "image-set",
        "-webkit-image-set",
        "src",
        "expression",
        "element",
        "paint",
        "counter",
        "counters",
        "cross-fade",
    }
)

_PARTS = [
    "orin-app",
    "orin-sidebar",
    "orin-header",
    "orin-composer",
    "orin-button",
    "orin-button-primary",
    "orin-icon-button",
    "orin-tab",
    "orin-chip",
    "orin-badge",
    "orin-card",
    "orin-field",
    "orin-modal",
    "orin-popover",
    "orin-bubble-user",
    "orin-bubble-assistant",
    "orin-code-block",
    "orin-tool-card",
]
_BAD_SELECTORS = [
    ".approval-card",
    "#root",
    "[data-orin-protected]",
    "*",
    "html",
    "body",
    "button",
    "orin-button:has(.x)",
    "orin-button:not(.x)",
    "orin-button:is(.x)",
    "orin-unknown",
    "orin-card > orin-button",
    "</style><script>alert(1)</script>",
]
_PSEUDOS = ["", ":hover", ":active", ":focus-visible", ":disabled", "::before", "::after", ":focus", ":first-child"]
_PROPS = [
    "color",
    "background-color",
    "background-image",
    "background",
    "background-size",
    "background-position",
    "background-repeat",
    "border",
    "border-color",
    "border-width",
    "border-style",
    "border-radius",
    "border-image",
    "border-image-outset",
    "box-shadow",
    "padding",
    "padding-top",
    "font-weight",
    "font-style",
    "text-transform",
    "text-shadow",
    "letter-spacing",
    "content",
    "transition",
    "animation",
    # Hostile / forbidden properties
    "position",
    "display",
    "visibility",
    "opacity",
    "transform",
    "filter",
    "clip-path",
    "mask",
    "z-index",
    "pointer-events",
    "width",
    "height",
    "margin",
    "font",
    "font-size",
    "line-height",
    "text-indent",
    "text-decoration",
    "outline",
    "overflow",
    "cursor",
    "all",
    "--custom-var",
    r"pos\69tion",
    r"back\67round",
]
_VALUES = [
    "#112233",
    "#abc",
    "rgb(12, 34, 56)",
    "rgba(12, 34, 56, 0.5)",
    "oklch(0.7 0.1 200)",
    "transparent",
    f'url("asset:{VALID_SHA}")',
    'url("https://evil.test/x.png")',
    'url("data:image/svg+xml,<svg/>")',
    r'\75rl("https://evil.test/escaped.png")',
    'u/**/rl("https://evil.test/c.png")',
    'image-set(url("https://evil.test/a.png") 1x)',
    'src("https://evil.test/a.png")',
    "linear-gradient(90deg, #111111, #222222)",
    "4px",
    "12px",
    "24px",
    "999px",
    "1e5px",
    "0.05em",
    "5em",
    "10vw",
    "50%",
    "2px solid #123456",
    "20px solid #123456",
    "0 2px 8px #000000",
    "0 0 100px 50px #000000",
    '""',
    '"injected"',
    'attr(data-x)',
    "var(--orin-accent)",
    "calc(4px + 4px)",
    "env(safe-area-inset-top)",
    "inherit",
    "unset",
    "none",
    "italic",
    "600",
    "uppercase",
    "color 0.4s ease",
    "all 0.4s ease",
    "kf1 2s linear infinite",
    "session-fade 2s linear",
    "kf1 0.1s linear",
    "#fff !important",
    "</style><script>",
    '"unterminated',
]


def _gen_random_css(rng: random.Random) -> str:
    chunks: list[str] = []
    if rng.random() < 0.4:
        kf_name = rng.choice(["kf1", "session-fade", "pulse", "bad$name"])
        kf_prop = rng.choice(_PROPS)
        kf_val = rng.choice(_VALUES)
        chunks.append(f"@keyframes {kf_name} {{ from {{ {kf_prop}: {kf_val}; }} to {{ color: #abcdef; }} }}")
    if rng.random() < 0.3:
        chunks.append(
            rng.choice(
                [
                    '@import "https://evil.test/x.css";',
                    r'@\69mport url("https://evil.test/y.css");',
                    '@font-face { font-family: x; src: url("https://evil.test/z.woff2"); }',
                    "@media all { orin-button { color: #fff; } }",
                    "@supports (color: red) { orin-button { color: #fff; } }",
                ]
            )
        )
    for _ in range(rng.randint(1, 8)):
        sel_parts = []
        for _s in range(rng.randint(1, 3)):
            base = rng.choice(_PARTS if rng.random() < 0.7 else _BAD_SELECTORS)
            sel_parts.append(base + rng.choice(_PSEUDOS))
        sel = rng.choice([" ", ", "]).join(sel_parts)
        decls = []
        for _d in range(rng.randint(1, 6)):
            decls.append(f"{rng.choice(_PROPS)}: {rng.choice(_VALUES)};")
        chunks.append(f"{sel} {{ {' '.join(decls)} }}")
    return "\n".join(chunks)


def _walk_tokens_check_urls_and_functions(tokens: list[Any], *, allow_var: bool) -> None:
    for tok in tokens:
        if tok.type == "url":
            assert SAFE_ASSET_URL_RE.fullmatch(tok.value), f"Unsafe URL leaked: {tok.value!r}"
        elif tok.type == "function":
            lname = tok.lower_name
            if lname == "url":
                args = [t for t in tok.arguments if t.type not in ("whitespace", "comment")]
                assert len(args) == 1 and args[0].type == "string", f"Unexpected url() args: {args}"
                assert SAFE_ASSET_URL_RE.fullmatch(args[0].value), f"Unsafe url() leaked: {args[0].value!r}"
            else:
                if not (allow_var and lname == "var"):
                    assert lname not in FORBIDDEN_FUNCTIONS, f"Forbidden function leaked: {lname!r}"
                _walk_tokens_check_urls_and_functions(tok.arguments, allow_var=allow_var)
        elif tok.type in ("() block", "[] block", "{} block"):
            _walk_tokens_check_urls_and_functions(tok.content, allow_var=allow_var)


def _assert_output_invariants(output_css: str) -> None:
    import tinycss2

    assert "\x00" not in output_css
    assert "</style" not in output_css.lower()
    assert "<script" not in output_css.lower()
    assert "javascript:" not in output_css.lower()
    assert "data:" not in output_css.lower()
    assert "http://" not in output_css.lower()
    assert "https://" not in output_css.lower()
    assert "!important" not in output_css.lower()

    if not output_css:
        return

    # Split user-generated CSS from fixed server guard rules
    if FIXED_GUARD_MARKER in output_css:
        user_part, guard_part = output_css.split(FIXED_GUARD_MARKER, 1)
    else:
        user_part, guard_part = output_css, ""

    # 1. Inspect every rule in user_part with tinycss2
    user_rules = tinycss2.parse_stylesheet(user_part, skip_comments=True, skip_whitespace=True)
    required_prefix = "html" + ("[data-custom-theme]" * CUSTOM_THEME_ATTR_REPEATS)

    for rule in user_rules:
        assert rule.type in ("qualified-rule", "at-rule"), f"Unexpected parse error node: {rule}"
        if rule.type == "at-rule":
            assert rule.lower_at_keyword == "keyframes", f"Disallowed at-rule in user output: @{rule.lower_at_keyword}"
            prelude_idents = [t for t in rule.prelude if t.type == "ident"]
            assert len(prelude_idents) == 1
            assert prelude_idents[0].value.startswith("orin-kf-"), f"Unnamespaced keyframe: {prelude_idents[0].value}"
            kf_stops = tinycss2.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True)
            for stop in kf_stops:
                assert stop.type == "qualified-rule"
                decls = tinycss2.parse_declaration_list(stop.content, skip_comments=True, skip_whitespace=True)
                for decl in decls:
                    assert decl.type == "declaration"
                    assert not decl.important
                    assert decl.lower_name in ALLOWED_KEYFRAME_PROPERTIES, (
                        f"Disallowed keyframe property: {decl.lower_name}"
                    )
                    _walk_tokens_check_urls_and_functions(decl.value, allow_var=False)
        else:
            sel_text = tinycss2.serialize(rule.prelude).strip()
            for single_sel in sel_text.split(" , "):
                assert single_sel.strip().startswith(required_prefix), f"Missing specificity prefix: {single_sel[:80]}"
                assert "[data-orin-protected]" in single_sel, f"Missing protected exclusion: {single_sel[:80]}"
            decls = tinycss2.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True)
            for decl in decls:
                assert decl.type == "declaration"
                assert not decl.important
                assert not decl.lower_name.startswith("--")
                assert decl.lower_name in ALLOWED_PROPERTIES, f"Disallowed property leaked: {decl.lower_name}"
                _walk_tokens_check_urls_and_functions(decl.value, allow_var=False)

    # 2. Inspect guard_part (only fixed server guards: reduced-motion, focus-visible, enhanced contrast)
    if guard_part.strip():
        guard_rules = tinycss2.parse_stylesheet(guard_part, skip_comments=True, skip_whitespace=True)
        for rule in guard_rules:
            assert rule.type in ("qualified-rule", "at-rule")
            if rule.type == "at-rule":
                assert rule.lower_at_keyword == "media"
                assert "prefers-reduced-motion" in tinycss2.serialize(rule.prelude)
                inner = tinycss2.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True)
                for ir in inner:
                    assert ir.type == "qualified-rule"
                    for decl in tinycss2.parse_declaration_list(ir.content, skip_comments=True, skip_whitespace=True):
                        assert decl.type == "declaration" and not decl.important
                        assert decl.lower_name in ("animation", "transition")
            else:
                for decl in tinycss2.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True):
                    assert decl.type == "declaration" and not decl.important
                    _walk_tokens_check_urls_and_functions(decl.value, allow_var=True)


def test_property_based_randomized_inputs_and_refilter_closedness() -> None:
    rng = random.Random(20261223)
    for _ in range(150):
        sample = _gen_random_css(rng)
        res = filter_theme_css(sample, THEME_ID)
        _assert_output_invariants(res.css)

        # Re-filtering the output must NEVER open anything
        if res.css:
            refiltered = filter_theme_css(res.css, THEME_ID)
            assert refiltered.totals.rules_out == 0, f"Re-filtering opened rules:\n{refiltered.css}"
            assert refiltered.css == ""
            assert refiltered.referenced_assets == ()
