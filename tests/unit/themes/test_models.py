"""Unit tests for theme JSON parsing, Draft 2020-12 schema validation and extra invariants."""

from __future__ import annotations

import copy
import json
import math
from typing import Any

import pytest

from agentos.themes.models import (
    MAX_THEME_JSON_BYTES,
    MAX_VALIDATION_PROBLEMS,
    ThemeValidationError,
    canonical_theme_json,
    collect_asset_refs,
    parse_theme_json,
    rewrite_asset_refs,
    validate_asset_kinds,
    validate_theme,
)

SHA_IMG_1 = "a" * 64
SHA_IMG_2 = "b" * 64
SHA_FONT_1 = "c" * 64
SHA_FONT_2 = "d" * 64


def make_minimal_theme(**overrides: Any) -> dict[str, Any]:
    theme: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Tema Teste",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#101218",
                    "surface": "#1a1d26",
                    "text": "#f0f2f8",
                    "accent": "#7c5cff",
                }
            }
        },
    }
    theme.update(overrides)
    return theme


def test_validate_minimal_and_full_theme() -> None:
    minimal = make_minimal_theme()
    validated = validate_theme(minimal)
    assert validated == minimal
    assert validated is not minimal

    full = make_minimal_theme(
        author="Carlos",
        version="1.2.3",
        description="Um tema completo para testes",
        typography={
            "ui": {
                "stack": "orin",
                "faces": [
                    {"asset": f"asset:{SHA_FONT_1}", "weight": [400, 700], "style": "normal"}
                ],
            },
            "code": {
                "stack": "mono",
                "faces": [
                    {"asset": f"asset:{SHA_FONT_2}", "weight": [400, 400], "style": "italic"}
                ],
            },
        },
        shape={
            "radius": 1.25,
            "borderWidth": 2,
            "glass": 0.8,
            "bubble": {"shape": "manga", "tail": True},
        },
        parts={
            "button": {
                "background": {
                    "type": "gradient",
                    "kind": "linear",
                    "angle": 90,
                    "stops": [
                        {"color": "#112233", "at": 0},
                        {"color": "token:--orin-accent", "at": 50},
                        {"color": "#445566", "at": 50},
                        {"color": "#778899", "at": 100},
                    ],
                },
                "color": "#ffffff",
                "radius": 12,
                "border": {"color": "#334455", "width": 2, "style": "solid"},
                "shadow": [
                    {"x": 4, "y": -6, "blur": 14, "spread": 4, "color": "#00000080"},
                    {"x": 20, "y": 20, "blur": 24, "spread": 24, "color": "#000", "inset": True},
                ],
                "frame": {"image": f"asset:{SHA_IMG_1}", "slice": [8, 8, 8, 8], "width": 8},
                "states": {
                    "hover": {
                        "background": {
                            "type": "texture",
                            "image": f"asset:{SHA_IMG_2}",
                            "repeat": "repeat",
                        }
                    }
                },
            }
        },
        images={
            "app-background": {
                "image": f"asset:{SHA_IMG_1}",
                "fit": "cover",
                "blur": 16,
                "opacity": 0.7,
                "veil": {"color": "#000000", "strength": 0.4},
            }
        },
        layout={
            "sidebar": {"side": "right", "style": "floating", "initial": "open"},
            "header": "compact",
            "density": "normal",
            "composer": {"style": "floating", "width": "wide"},
            "codePanel": "left",
        },
        terminal={
            "background": "#0d0f14",
            "foreground": "#e6e9f2",
            "cursor": "token:--orin-accent",
            "ansi": [f"#{i:x}{i:x}{i:x}" for i in range(16)],
        },
    )
    assert validate_theme(full) == full


def test_rejects_unknown_extra_fields() -> None:
    bad = make_minimal_theme(extraField="nope")
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert exc_info.value.problems
    assert all("path" in p and "message" in p for p in exc_info.value.problems)


@pytest.mark.parametrize(
    "bad_value",
    [
        "Tema\nInvalido",
        "Tema\rInvalido",
        "Tema\tInvalido",
        "Tema\x00Invalido",
        "Tema\x7fInvalido",
        "Tema\u202eBidi",
        "Tema\u200fBidi",
        "Tema\u2066Bidi",
    ],
)
def test_rejects_control_newline_and_bidi_chars(bad_value: str) -> None:
    bad = make_minimal_theme(name=bad_value)
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert any("name" in p["path"] for p in exc_info.value.problems)


def test_rejects_trailing_newline_in_regex_fields() -> None:
    # Python regex `$` matches before a trailing `\n` unless checked explicitly.
    bad_hex = make_minimal_theme()
    bad_hex["variants"]["dark"]["palette"]["accent"] = "#7c5cff\n"
    with pytest.raises(ThemeValidationError):
        validate_theme(bad_hex)

    bad_version = make_minimal_theme(version="1.0.0\n")
    with pytest.raises(ThemeValidationError):
        validate_theme(bad_version)

    bad_asset = make_minimal_theme(images={"mascot": {"image": f"asset:{SHA_IMG_1}\n"}})
    with pytest.raises(ThemeValidationError):
        validate_theme(bad_asset)


def test_rejects_non_finite_numbers_in_json_and_dict() -> None:
    raw_nan = '{"schemaVersion": 1, "name": "X", "shape": {"radius": NaN}, "variants": {"dark": {"palette": {"background": "#000", "surface": "#111", "text": "#fff", "accent": "#f00"}}}}'
    with pytest.raises(ThemeValidationError):
        parse_theme_json(raw_nan)

    raw_inf = raw_nan.replace("NaN", "Infinity")
    with pytest.raises(ThemeValidationError):
        parse_theme_json(raw_inf)

    bad_dict = make_minimal_theme(shape={"radius": math.nan})
    with pytest.raises(ThemeValidationError):
        validate_theme(bad_dict)

    bad_inf_dict = make_minimal_theme(shape={"radius": math.inf})
    with pytest.raises(ThemeValidationError):
        validate_theme(bad_inf_dict)


def test_rejects_duplicate_json_keys() -> None:
    raw_dup = (
        '{"schemaVersion": 1, "name": "A", "name": "B", '
        '"variants": {"dark": {"palette": {"background": "#000", "surface": "#111", "text": "#fff", "accent": "#f00"}}}}'
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        parse_theme_json(raw_dup)
    assert any("duplicate" in p["message"].lower() for p in exc_info.value.problems)


def test_shadow_outward_reach_limit() -> None:
    # Boundary: max(|-10|, 4) + 10 + 4 = 24 -> allowed
    ok = make_minimal_theme(
        parts={
            "card": {
                "shadow": [{"x": -10, "y": 4, "blur": 10, "spread": 4, "color": "#000"}]
            }
        }
    )
    validate_theme(ok)

    # Exceeds: max(|10|, |-12|) + 10 + 3 = 25 -> rejected
    bad = make_minimal_theme(
        parts={
            "card": {
                "shadow": [{"x": 10, "y": -12, "blur": 10, "spread": 3, "color": "#000"}]
            }
        }
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert any("parts.card.shadow" in p["path"] for p in exc_info.value.problems)

    # Nested inside state -> also rejected
    bad_state = make_minimal_theme(
        parts={
            "button": {
                "states": {
                    "hover": {
                        "shadow": [{"x": 20, "y": 0, "blur": 10, "spread": 0, "color": "#000"}]
                    }
                }
            }
        }
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad_state)
    assert any("parts.button.states.hover.shadow" in p["path"] for p in exc_info.value.problems)


def test_gradient_stops_must_be_in_ascending_order() -> None:
    bad = make_minimal_theme(
        parts={
            "header": {
                "background": {
                    "type": "gradient",
                    "kind": "linear",
                    "stops": [
                        {"color": "#111", "at": 60},
                        {"color": "#222", "at": 40},
                    ],
                }
            }
        }
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert any("stops" in p["path"] for p in exc_info.value.problems)


def test_face_weight_min_le_max() -> None:
    bad = make_minimal_theme(
        typography={
            "ui": {
                "stack": "orin",
                "faces": [{"asset": f"asset:{SHA_FONT_1}", "weight": [700, 400]}],
            }
        }
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert any("weight" in p["path"] for p in exc_info.value.problems)


def test_theme_json_size_limit_256kb() -> None:
    big_raw = (" " * (MAX_THEME_JSON_BYTES + 10)).encode("utf-8")
    with pytest.raises(ThemeValidationError):
        parse_theme_json(big_raw)

    # Also enforce when validating an in-memory dict (e.g. huge invalid payload or many tokens)
    many_tokens = make_minimal_theme()
    many_tokens["variants"]["dark"]["tokens"] = {f"--x-{i}": "#123456" for i in range(15000)}
    with pytest.raises(ThemeValidationError):
        validate_theme(many_tokens)


def test_validation_error_caps_problems_at_20() -> None:
    bad = make_minimal_theme(
        variants={
            "dark": {
                "palette": {
                    "background": "bad",
                    "surface": "bad",
                    "text": "bad",
                    "accent": "bad",
                },
                "tokens": {f"--bad-{i}": "nope" for i in range(40)},
            }
        }
    )
    with pytest.raises(ThemeValidationError) as exc_info:
        validate_theme(bad)
    assert 1 <= len(exc_info.value.problems) <= MAX_VALIDATION_PROBLEMS


def test_collect_asset_refs_and_kind_validation() -> None:
    theme = make_minimal_theme(
        typography={
            "ui": {"stack": "orin", "faces": [{"asset": f"asset:{SHA_FONT_1}"}]},
            "code": {"stack": "mono", "faces": [{"asset": f"asset:{SHA_FONT_2}"}]},
        },
        parts={
            "card": {
                "background": {"type": "texture", "image": f"asset:{SHA_IMG_1}"},
                "frame": {"image": f"asset:{SHA_IMG_2}", "slice": [4, 4, 4, 4], "width": 4},
            }
        },
        images={"mascot": {"image": f"asset:{SHA_IMG_1}"}},
    )
    refs = collect_asset_refs(theme)
    assert refs.fonts == frozenset({SHA_FONT_1, SHA_FONT_2})
    assert refs.images == frozenset({SHA_IMG_1, SHA_IMG_2})
    assert refs.all == frozenset({SHA_FONT_1, SHA_FONT_2, SHA_IMG_1, SHA_IMG_2})

    # Correct kinds pass
    validate_asset_kinds(
        theme,
        {
            SHA_FONT_1: "font",
            SHA_FONT_2: "font",
            SHA_IMG_1: "image",
            SHA_IMG_2: "image",
        },
    )

    # Image used as font fails
    with pytest.raises(ThemeValidationError):
        validate_asset_kinds(
            theme,
            {
                SHA_FONT_1: "image",
                SHA_FONT_2: "font",
                SHA_IMG_1: "image",
                SHA_IMG_2: "image",
            },
        )

    # Font used as image fails
    with pytest.raises(ThemeValidationError):
        validate_asset_kinds(
            theme,
            {
                SHA_FONT_1: "font",
                SHA_FONT_2: "font",
                SHA_IMG_1: "font",
                SHA_IMG_2: "image",
            },
        )

    # Same hash used for both font and image in theme fails validate_theme
    conflict = copy.deepcopy(theme)
    conflict["images"]["mascot"]["image"] = f"asset:{SHA_FONT_1}"
    with pytest.raises(ThemeValidationError):
        validate_theme(conflict)


def test_field_focus_state_only_allows_background_and_color() -> None:
    ok = make_minimal_theme(
        parts={
            "field": {
                "states": {
                    "focus": {
                        "background": "#12151f",
                        "color": "#ffffff",
                    }
                }
            }
        }
    )
    validate_theme(ok)

    bad = make_minimal_theme(
        parts={
            "field": {
                "states": {
                    "focus": {
                        "borderColor": "#7c5cff",
                    }
                }
            }
        }
    )
    with pytest.raises(ThemeValidationError):
        validate_theme(bad)


def test_rewrite_asset_refs_and_canonical_json() -> None:
    theme = make_minimal_theme(
        images={"mascot": {"image": f"asset:{SHA_IMG_1}"}},
        parts={"card": {"frame": {"image": f"asset:{SHA_IMG_1}", "slice": [1, 1, 1, 1], "width": 2}}},
    )
    rewritten = rewrite_asset_refs(theme, {SHA_IMG_1: SHA_IMG_2})
    assert rewritten["images"]["mascot"]["image"] == f"asset:{SHA_IMG_2}"
    assert rewritten["parts"]["card"]["frame"]["image"] == f"asset:{SHA_IMG_2}"
    assert theme["images"]["mascot"]["image"] == f"asset:{SHA_IMG_1}"

    a = canonical_theme_json({"b": 1, "a": 2})
    b = canonical_theme_json({"a": 2, "b": 1})
    assert a == b
    assert json.loads(a.decode("utf-8")) == {"a": 2, "b": 1}


def test_sticker_motion_accepts_a_preset_or_ordered_steps() -> None:
    def problems(motion: dict[str, Any], slot: str = "sticker-top-right") -> list[str]:
        theme = make_minimal_theme(images={slot: {"image": "asset:" + "a" * 64, "motion": motion}})
        try:
            validate_theme(theme)
        except ThemeValidationError as exc:
            return [problem["path"] for problem in exc.problems]
        return []

    path = "images.sticker-top-right.motion"
    assert problems({"preset": "float", "intensity": 1.5, "duration": 8}) == []
    assert problems({"steps": [{"at": 0, "rotate": -4}, {"at": 100, "y": -8, "scaleY": 1.1}], "alternate": True}) == []

    assert problems({"duration": 3}) == [path]
    assert problems({"preset": "spin", "steps": [{"at": 0}, {"at": 100}]}) == [path]
    assert problems({"steps": [{"at": 60}, {"at": 20}]}) == [f"{path}.steps"]
    assert problems({"preset": "explode"}) == [f"{path}.preset"]
    assert problems({"steps": [{"at": 0, "rotate": 9999}, {"at": 100}]}) == [f"{path}.steps[0].rotate"]
    assert problems({"preset": "float", "duration": 0.1}) == [f"{path}.duration"]
    assert problems({"preset": "float"}, slot="mascot") == ["images.mascot"]
