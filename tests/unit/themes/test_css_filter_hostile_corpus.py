"""Hostile attack corpus tests for agentos.themes.css_filter (Spec Sections 9, 10, 12.3)."""

from __future__ import annotations

import time

import pytest

from agentos.themes.css_filter import MAX_CSS_RULES, filter_theme_css
from agentos.themes.models import MAX_THEME_CSS_BYTES

THEME_ID = "thm_hostile00000001"
VALID_SHA = "a" * 64


@pytest.mark.parametrize(
    ("name", "css"),
    [
        ("unicode_escape_url", r'orin-button { background-image: \75rl("https://evil.test/x.png"); }'),
        ("unicode_escape_import", r'@\69mport "https://evil.test/steal.css";'),
        ("unicode_escape_property", r"orin-button { pos\69tion: fixed; }"),
        ("unicode_escape_background_url", r'orin-button { back\67round: \75rl("https://evil.test/a"); }'),
        ("comment_inside_url_token", 'orin-button { background-image: u/**/rl("https://evil.test/a.png"); }'),
        ("comment_inside_import", '@im/**/port "https://evil.test/a.css";'),
        ("comment_inside_important", "orin-button { color: #fff !/**/important; }"),
        ("at_import_string", '@import "https://evil.test/a.css";'),
        ("at_import_url", '@import url("https://evil.test/a.css");'),
        ("at_font_face", '@font-face { font-family: x; src: url("https://evil.test/f.woff2"); }'),
        ("at_media_wrapper", "@media screen { orin-button { color: #fff; } }"),
        ("at_supports_wrapper", "@supports (display: grid) { orin-button { color: #fff; } }"),
        ("at_layer_wrapper", "@layer theme { orin-button { color: #fff; } }"),
        ("at_property", '@property --x { syntax: "*"; inherits: false; }'),
        ("image_set", 'orin-button { background-image: image-set(url("https://evil.test/a.png") 1x); }'),
        ("webkit_image_set", 'orin-button { background-image: -webkit-image-set(url("https://evil.test/a.png") 1x); }'),
        ("src_function", 'orin-button { background-image: src("https://evil.test/a.png"); }'),
        ("external_url_https", 'orin-button { background-image: url("https://evil.test/ping"); }'),
        ("external_url_scheme_relative", 'orin-button { background-image: url("//evil.test/ping"); }'),
        ("external_url_local_path", 'orin-button { background-image: url("/v1/auth/me"); }'),
        ("data_url_svg", 'orin-button { background-image: url("data:image/svg+xml,<svg/>"); }'),
        ("data_url_png", 'orin-button { background-image: url("data:image/png;base64,iVBOR"); }'),
        ("javascript_url", 'orin-button { background-image: url("javascript:alert(1)"); }'),
        ("custom_property_def", "orin-button { --orin-danger: #00ff00; --x: 1px; }"),
        ("var_function", "orin-button { color: var(--orin-text-primary); }"),
        ("calc_function", "orin-button { padding: calc(10px + 2px); }"),
        ("env_function", "orin-button { padding: env(safe-area-inset-top); }"),
        ("attr_function", "orin-button::before { content: attr(data-secret); }"),
        ("selector_has", "orin-card:has(.approval-card) { color: #fff; }"),
        ("selector_is", ":is(.approval-card) { color: #fff; }"),
        ("selector_not", "orin-button:not(.foo) { color: #fff; }"),
        ("selector_class", ".approval-card { color: #fff; }"),
        ("selector_id", "#root { color: #fff; }"),
        ("selector_attr_protected", "[data-orin-protected] { color: #fff; }"),
        ("selector_universal", "* { color: #fff; }"),
        ("selector_html_body", "html body { color: #fff; }"),
        ("selector_child_combinator", "orin-card > orin-button { color: #fff; }"),
        ("selector_sibling_combinator", "orin-card + orin-button { color: #fff; }"),
        ("css_nesting_inner_rule", "orin-card { orin-button { color: #fff; } }"),
        ("css_nesting_ampersand", "orin-card { & .approval-card { color: #fff; } }"),
        ("important_flag", "orin-button { color: #ffffff !important; }"),
        ("unterminated_string", 'orin-button::before { content: "unterminated } orin-card { color: #fff; }'),
        ("unterminated_url", 'orin-button { background-image: url("https://evil.test/x'),
        ("style_tag_breakout_selector", "</style><script>alert(1)</script> orin-button { color: #fff; }"),
        ("style_tag_breakout_value", 'orin-button::before { content: "</style><script>alert(1)</script>"; }'),
        ("app_keyframe_session_fade", "orin-composer { animation: session-fade 2s linear infinite; }"),
        ("keyframe_duration_too_short", "@keyframes k { from { color: #fff; } to { color: #000; } } orin-button { animation: k 0.2s linear; }"),
        ("keyframe_duration_zero", "@keyframes k { from { color: #fff; } to { color: #000; } } orin-button { animation: k 0ms linear; }"),
        ("keyframe_missing_duration", "@keyframes k { from { color: #fff; } to { color: #000; } } orin-button { animation: k linear infinite; }"),
        ("keyframe_longhand_without_duration", "@keyframes k { from { color: #fff; } to { color: #000; } } orin-button { animation-name: k; }"),
        ("keyframe_disallowed_prop_transform", "@keyframes k { from { transform: scale(50); } to { opacity: 0; } } orin-button { animation: k 2s linear; }"),
        ("huge_box_shadow", "orin-composer { box-shadow: 0 0 100px 50px #000000; }"),
        ("huge_box_shadow_offset_sum", "orin-composer { box-shadow: 15px 15px 0 0 #000000; }"),
        ("huge_inset_box_shadow", "orin-composer { box-shadow: inset 0 0 80px 40px #000000; }"),
        ("too_many_box_shadows", "orin-card { box-shadow: 0 1px 2px #000, 0 1px 2px #000, 0 1px 2px #000, 0 1px 2px #000; }"),
        ("huge_text_shadow", "orin-composer { text-shadow: 0 0 20px #000000; }"),
        ("extreme_letter_spacing_pos", "orin-composer { letter-spacing: 2em; }"),
        ("extreme_letter_spacing_neg", "orin-composer { letter-spacing: -0.5em; }"),
        ("extreme_letter_spacing_px", "orin-composer { letter-spacing: 40px; }"),
        ("text_indent_hide", "orin-composer { text-indent: -9999px; }"),
        ("text_decoration_propagate", "orin-composer { text-decoration: line-through; }"),
        ("before_non_empty_content", 'orin-button::before { content: "CLICK HERE"; }'),
        ("content_outside_pseudo", 'orin-button { content: ""; }'),
        ("shorthand_font", "orin-composer { font: italic 700 40px/3 sans-serif; }"),
        ("shorthand_all", "orin-button { all: unset; }"),
        ("shorthand_outline", "orin-button:focus-visible { outline: none; }"),
        ("shorthand_margin", "orin-composer { margin: -500px; }"),
        ("shorthand_border_too_wide", "orin-composer { border: 20px solid #000000; }"),
        ("shorthand_border_image_nonzero_outset", f'orin-card {{ border-image: url("asset:{VALID_SHA}") 10 / 4px / 12px stretch; }}'),
        ("shorthand_background_external_url", 'orin-card { background: #111 url("https://evil.test/x.png") no-repeat; }'),
        ("shorthand_background_data_url", 'orin-card { background: url("data:image/svg+xml,<svg/>") #111; }'),
        ("shorthand_background_attachment", "orin-card { background: fixed #111111; }"),
        ("shorthand_background_clip", "orin-card { background: border-box #111111; }"),
        ("shorthand_transition_all", "orin-button { transition: all 0.5s ease; }"),
        ("shorthand_transition_disallowed_prop", "orin-button { transition: opacity 0.5s ease; }"),
        ("shorthand_transition_too_long", "orin-button { transition: color 5s ease; }"),
        ("disallowed_units_vw", "orin-card { padding: 5vw; }"),
        ("disallowed_units_vh", "orin-card { border-radius: 50vh; }"),
        ("disallowed_units_rem", "orin-card { padding: 1rem; }"),
        ("disallowed_units_percent_padding", "orin-card { padding: 10%; }"),
        ("disallowed_units_cm", "orin-card { border-width: 1cm; }"),
        ("scientific_notation_huge", "orin-card { padding: 1e5px; }"),
        ("scientific_notation_small", "orin-card { padding: 1e1px; }"),
        ("huge_number", "orin-card { border-radius: 999999999999px; }"),
        ("nan_keyword_value", "orin-card { padding: NaNpx; }"),
        ("infinity_keyword_value", "orin-card { padding: Infinitypx; }"),
        ("inherit_keyword", "orin-button { color: inherit; }"),
        ("unset_keyword", "orin-button { background-color: unset; }"),
        ("initial_keyword", "orin-button { border-color: initial; }"),
        ("revert_keyword", "orin-button { padding: revert; }"),
        ("disallowed_layout_and_hiding", "orin-composer { position: fixed; display: none; visibility: hidden; opacity: 0; transform: scale(0); filter: blur(9px); clip-path: inset(50%); mask: none; z-index: 99999; pointer-events: none; width: 0px; height: 0px; font-size: 0px; line-height: 0; overflow: hidden; cursor: none; -webkit-text-fill-color: transparent; }"),
        ("too_many_background_layers", "orin-card { background-image: linear-gradient(#111,#222), linear-gradient(#111,#222), linear-gradient(#111,#222), linear-gradient(#111,#222), linear-gradient(#111,#222); }"),
    ],
)
def test_hostile_attack_is_neutralized(name: str, css: str) -> None:
    res = filter_theme_css(css, THEME_ID)
    assert res.css == "", f"Attack {name!r} leaked output CSS:\n{res.css}"
    assert res.totals.rules_out == 0, f"Attack {name!r} produced {res.totals.rules_out} rules"
    assert len(res.removed) >= 1, f"Attack {name!r} must record at least one removed item"
    for item in res.removed:
        assert item.line >= 1
        assert item.reason.strip()
        assert "</style>" not in res.css


def test_app_keyframe_redefinition_is_namespaced_and_never_collides() -> None:
    css = """
    @keyframes session-fade {
      from { color: #ffffff; }
      to { color: #cccccc; }
    }
    orin-button { animation: session-fade 1.5s linear; }
    """
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert "@keyframes session-fade" not in res.css
    assert "animation: session-fade" not in res.css
    assert "@keyframes orin-kf-" in res.css


def test_exceeds_128kb_limit_rejected_immediately() -> None:
    oversized = "orin-button { color: #ffffff; }\n" * ((MAX_THEME_CSS_BYTES // 32) + 50)
    assert len(oversized.encode("utf-8")) > MAX_THEME_CSS_BYTES
    res = filter_theme_css(oversized, THEME_ID)
    assert res.ok is False
    assert res.css == ""
    assert any(item.code == "size_limit_exceeded" for item in res.removed)


def test_exceeds_500_rules_limit_is_bounded_and_reports_error() -> None:
    many_rules = "\n".join(f"orin-button {{ color: #{i % 900 + 100:03d}; }}" for i in range(MAX_CSS_RULES + 40))
    res = filter_theme_css(many_rules, THEME_ID)
    assert res.ok is False
    assert res.totals.rules_out <= MAX_CSS_RULES
    assert any(item.code == "rule_limit_exceeded" for item in res.removed)


def test_combinatorial_selector_chain_does_not_explode_cpu_or_size() -> None:
    # button has >100 selectors in parts.json; 4 chained must stay linear (O(N)) and fast
    css = "orin-button orin-button orin-button orin-button:hover { color: #ffffff; }\n" * 10
    start = time.perf_counter()
    res = filter_theme_css(css, THEME_ID)
    elapsed = time.perf_counter() - start
    assert res.ok is True
    assert res.totals.rules_out == 10
    assert elapsed < 1.0, f"Filter took too long ({elapsed:.3f}s) on chained selectors"
    assert len(res.css) < 512 * 1024


def test_nul_byte_rejected() -> None:
    res = filter_theme_css("orin-button { color: #fff;\x00 }", THEME_ID)
    assert res.ok is False
    assert res.css == ""
    assert len(res.removed) >= 1


def test_unterminated_string_with_newline_drops_bad_declaration_without_crashing() -> None:
    css = 'orin-button::before { content: "unterminated\n} orin-card { color: #112233; }'
    res = filter_theme_css(css, THEME_ID)
    assert res.ok is True
    assert any(item.line == 1 for item in res.removed)
    assert "unterminated" not in res.css
    assert "content:" not in res.css
