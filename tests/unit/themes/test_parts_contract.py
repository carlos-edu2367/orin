"""Contract tests for the single-source-of-truth theme parts map."""

from __future__ import annotations

import json
import re
from pathlib import Path

from agentos.themes import PARTS_CONTRACT_PATH, load_parts_contract

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_PARTS_PATH = (
    REPO_ROOT / "frontend" / "src" / "features" / "themes" / "contract" / "parts.json"
)

EXPECTED_PARTS = (
    "app",
    "sidebar",
    "header",
    "composer",
    "button",
    "button-primary",
    "icon-button",
    "tab",
    "chip",
    "badge",
    "card",
    "field",
    "modal",
    "popover",
    "bubble-user",
    "bubble-assistant",
    "code-block",
    "tool-card",
)

ALLOWED_PROPERTIES = frozenset({"background", "color", "radius", "border", "shadow", "frame"})

FORBIDDEN_BASE_SELECTOR_RE = re.compile(
    r"(?:--danger\b|--destructive\b|--error\b|--disabled\b|\.is-active\b|\.is-selected\b|\.is-disabled\b|:disabled\b|\[aria-pressed|\[aria-selected)"
)


def test_backend_and_frontend_parts_json_are_identical() -> None:
    backend_text = PARTS_CONTRACT_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    frontend_text = FRONTEND_PARTS_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert frontend_text == backend_text
    assert json.loads(backend_text) == load_parts_contract()


def test_parts_contract_structure_and_invariants() -> None:
    contract = load_parts_contract()
    assert contract["version"] == 1

    parts = contract["parts"]
    assert isinstance(parts, dict)
    assert set(parts.keys()) == set(EXPECTED_PARTS)

    seen_selectors: dict[str, str] = {}

    for part_name in EXPECTED_PARTS:
        part_def = parts[part_name]
        selectors = part_def["selectors"]
        properties = part_def["properties"]
        variants = part_def["variants"]
        states = part_def["states"]
        preserved = part_def["preserved"]

        assert isinstance(selectors, list) and len(selectors) > 0, f"{part_name} needs selectors"
        assert isinstance(properties, list) and len(properties) > 0, f"{part_name} needs properties"
        assert set(properties).issubset(ALLOWED_PROPERTIES), f"{part_name} invalid properties"
        assert isinstance(variants, dict)
        assert isinstance(states, dict)
        assert isinstance(preserved, list)

        if "extends" in part_def:
            assert part_def["extends"] in EXPECTED_PARTS

        all_part_selectors = list(selectors)
        for variant_name, variant_def in variants.items():
            assert isinstance(variant_def, dict), f"{part_name}.variants.{variant_name}"
            v_selectors = variant_def["selectors"]
            assert isinstance(v_selectors, list) and len(v_selectors) > 0
            all_part_selectors.extend(v_selectors)

        assert not set(all_part_selectors) & set(preserved), f"{part_name} has selectors both base and preserved"

        for sel in all_part_selectors:
            assert isinstance(sel, str) and sel.startswith("."), f"Invalid selector {sel!r}"
            assert not FORBIDDEN_BASE_SELECTOR_RE.search(sel), (
                f"{part_name} selector {sel!r} must live in preserved/states, not base"
            )
            previous = seen_selectors.get(sel)
            assert previous is None or previous == part_name, (
                f"Selector {sel!r} duplicated across {previous!r} and {part_name!r}"
            )
            seen_selectors[sel] = part_name

    assert parts["button-primary"].get("extends") == "button"

    neutral = contract["neutral"]
    assert isinstance(neutral, dict) and len(neutral) > 0
    seen_neutral: dict[str, str] = {}
    for family, family_def in neutral.items():
        assert isinstance(family_def["reason"], str) and family_def["reason"].strip()
        n_selectors = family_def["selectors"]
        assert isinstance(n_selectors, list) and len(n_selectors) > 0
        for sel in n_selectors:
            assert isinstance(sel, str) and sel.startswith("."), f"Invalid neutral selector {sel!r}"
            assert not FORBIDDEN_BASE_SELECTOR_RE.search(sel), (
                f"Neutral selector {sel!r} ({family}) must live in preserved/states, not base"
            )
            assert sel not in seen_selectors, (
                f"Neutral selector {sel!r} ({family}) must not also be mapped in parts"
            )
            prev_neutral = seen_neutral.get(sel)
            assert prev_neutral is None, (
                f"Neutral selector {sel!r} duplicated across {prev_neutral!r} and {family!r}"
            )
            seen_neutral[sel] = family

    protected = contract["protected"]
    assert isinstance(protected, dict) and len(protected) > 0
    seen_protected: dict[str, str] = {}
    for family, family_def in protected.items():
        assert isinstance(family_def["reason"], str) and family_def["reason"].strip()
        p_selectors = family_def["selectors"]
        assert isinstance(p_selectors, list) and len(p_selectors) > 0
        for sel in p_selectors:
            assert isinstance(sel, str) and sel.startswith("."), (
                f"Invalid protected selector {sel!r}"
            )
            assert sel not in seen_selectors, (
                f"Protected selector {sel!r} ({family}) must not also be mapped in parts"
            )
            assert sel not in seen_neutral, (
                f"Protected selector {sel!r} ({family}) must not also be mapped in neutral"
            )
            prev_protected = seen_protected.get(sel)
            assert prev_protected is None, (
                f"Protected selector {sel!r} duplicated across {prev_protected!r} and {family!r}"
            )
            seen_protected[sel] = family
