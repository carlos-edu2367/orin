"""TDD regression tests for all 6 Red Team findings on the Wave 4A CSS filter."""

from __future__ import annotations

import pytest

from agentos.themes.css_filter import (
    FIXED_GUARD_MARKER,
    MAX_OUTPUT_CSS_BYTES,
    filter_theme_css,
)


class TestRedTeamFinding1And2BoxInflation:
    """Findings 1 (BLOCKER) & 2 (MAJOR): disallow padding, border widths, border shorthand, and border-image
    on orin-app and on EVERY ::before/::after selector."""

    @pytest.mark.parametrize(
        "css_input,expected_removed_props",
        [
            (
                "orin-app { padding: 24px; border: 8px solid #000; }",
                {"padding", "border"},
            ),
            (
                "orin-app { padding-top: 12px; border-width: 4px; border-left-width: 2px; border-top: 2px solid #fff; }",
                {"padding-top", "border-width", "border-left-width", "border-top"},
            ),
            (
                'orin-app { border-image: linear-gradient(#000, #fff) 1; border-image-width: 4px; }',
                {"border-image", "border-image-width"},
            ),
            (
                'orin-app::before { content: ""; padding: 24px; border: 8px solid #000; }',
                {"padding", "border"},
            ),
            (
                'orin-tool-card::before, orin-tool-card::after { background: #000; padding: 24px; border: 8px solid #000; }',
                {"padding", "border"},
            ),
            (
                'orin-bubble-user::after { border-width: 6px; padding-left: 16px; border-image-slice: 10; }',
                {"border-width", "padding-left", "border-image-slice"},
            ),
            (
                # Mixed selector list containing ::before must also block box-inflating props
                "orin-card, orin-card::before { padding: 12px; border: 4px solid #111; color: #fff; }",
                {"padding", "border"},
            ),
        ],
    )
    def test_rejects_box_inflation_on_app_and_pseudo_elements(
        self,
        css_input: str,
        expected_removed_props: set[str],
    ) -> None:
        res = filter_theme_css(css_input, "thm_rt1")
        assert res.ok is True
        user_css = res.css.split(FIXED_GUARD_MARKER)[0]
        removed_snippets = [item.snippet for item in res.removed]
        for prop in expected_removed_props:
            assert any(s.startswith(f"{prop}:") for s in removed_snippets), (
                f"Expected '{prop}' in removed items, got: {removed_snippets}"
            )
            assert f"  {prop}:" not in user_css

    def test_still_allows_color_and_background_on_app_and_pseudo_and_padding_on_normal_parts(self) -> None:
        css_input = """
        orin-app { background-color: #101014; color: #f4f4f8; border-color: #333; }
        orin-tool-card::before { background-color: #222; }
        orin-button { padding: 8px 16px; border: 2px solid #fff; }
        """
        res = filter_theme_css(css_input, "thm_rt1_ok")
        assert res.ok is True
        assert res.removed == ()
        assert "padding: 8px 16px;" in res.css
        assert "border: 2px solid #fff;" in res.css
        assert "background-color: #101014;" in res.css
        assert "background-color: #222;" in res.css


class TestRedTeamFinding3OutputSizeCap:
    """Finding 3 (MAJOR): 128 KB input expanding into 22 MB must hit the 1 MB output cap with ok=False."""

    def test_selector_expansion_bomb_hits_output_cap(self) -> None:
        chain = "orin-button orin-button orin-button orin-button"
        line = ", ".join([chain] * 24) + " { color: red; }\n"
        bomb = line * 110
        assert len(bomb.encode("utf-8")) <= 131_072

        res = filter_theme_css(bomb, "thm_bomb")
        assert res.ok is False
        assert len(res.css.encode("utf-8")) <= MAX_OUTPUT_CSS_BYTES
        assert res.css == ""
        assert any("1024" in p["message"] or "1 MB" in p["message"] for p in res.problems)


class TestRedTeamFinding4KeyframeMultiplesOf25:
    """Finding 4 (MAJOR): only multiples of 25% (0%, 25%, 50%, 75%, 100%, from, to) allowed in @keyframes."""

    def test_rejects_strobing_dense_stops_and_non_multiples_of_25(self) -> None:
        stops = []
        for i in range(10):
            stops.append(f"{i}0%, {i}4% {{ background-color: #000; }}")
            stops.append(f"{i}5%, {i}9% {{ background-color: #fff; }}")
        css_input = f"@keyframes strobe {{\n{''.join(stops)}\n}}\norin-app {{ animation: strobe 1s linear infinite; }}"

        res = filter_theme_css(css_input, "thm_strobe")
        assert res.ok is True
        # Non-multiples like 4%, 5%, 9%, 10%, 14%, 15%, ... must be rejected
        assert "4%" not in res.css
        assert "5%" not in res.css
        assert "10%" not in res.css
        assert "15%" not in res.css
        assert "30%" not in res.css
        assert any(item.code == "invalid_keyframe_stop" for item in res.removed)

    def test_allows_exact_multiples_of_25_and_from_to(self) -> None:
        css_input = """
        @keyframes gentle {
          from { background-color: #111; }
          25% { background-color: #222; }
          50% { background-color: #333; }
          75% { background-color: #222; }
          to { background-color: #111; }
        }
        orin-card { animation: gentle 2s ease infinite; }
        """
        res = filter_theme_css(css_input, "thm_gentle")
        assert res.ok is True
        assert res.removed == ()
        assert "25%" in res.css
        assert "50%" in res.css
        assert "75%" in res.css
        assert "from" in res.css
        assert "to" in res.css


class TestRedTeamFinding5ReducedMotionPseudoElements:
    """Finding 5 (MAJOR): all three reduced-motion guards must also cover ::before and ::after."""

    def test_reduced_motion_guards_cover_before_and_after_outside_where(self) -> None:
        css_input = """
        @keyframes pulse {
          0% { background-color: #000; }
          50% { background-color: #fff; }
          100% { background-color: #000; }
        }
        orin-card::before { content: ""; animation: pulse 1s linear infinite; }
        orin-card { animation: pulse 1s linear infinite; }
        """
        res = filter_theme_css(css_input, "thm_motion")
        assert res.ok is True
        assert "@media (prefers-reduced-motion: reduce)" in res.css
        # All three guards must emit ::before and ::after selectors outside :where(...)
        assert res.css.count(")::before") >= 3
        assert res.css.count(")::after") >= 3
        assert '[data-reduce-motion="true"]' in res.css
        assert "body.reduce-motion" in res.css


class TestRedTeamFinding6DeepNestingNoRecursionCrash:
    """Finding 6 (MINOR): deeply nested functions/blocks must never raise RecursionError or cause 500."""

    @pytest.mark.parametrize("depth", [25, 800, 3000])
    def test_deeply_nested_functions_never_crash(self, depth: int) -> None:
        nested = "orin-card { color: " + ("rgb(" * depth) + (")" * depth) + "; }\norin-button { color: #ff0000; }"
        res = filter_theme_css(nested, f"thm_nest_{depth}")
        # Must return a clean CssFilterResult without raising RecursionError
        assert isinstance(res.css, str)
        assert len(res.removed) >= 1
        assert "rgb(rgb(rgb(" not in res.css
