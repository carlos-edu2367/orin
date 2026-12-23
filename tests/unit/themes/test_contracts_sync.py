"""Contract synchronization tests between backend, frontend, schema, parts and tokens."""

from __future__ import annotations

import json
from pathlib import Path

from agentos.themes import (
    THEME_SCHEMA_PATH,
    TOKENS_CONTRACT_PATH,
    load_parts_contract,
    load_theme_schema,
    load_tokens_contract,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_CONTRACT_DIR = (
    REPO_ROOT / "frontend" / "src" / "features" / "themes" / "contract"
)


def test_tokens_json_identical_between_backend_and_frontend() -> None:
    backend_text = TOKENS_CONTRACT_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    frontend_text = (FRONTEND_CONTRACT_DIR / "tokens.json").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert frontend_text == backend_text
    assert json.loads(backend_text) == load_tokens_contract()


def test_theme_schema_json_identical_between_backend_and_frontend() -> None:
    backend_text = THEME_SCHEMA_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    frontend_text = (FRONTEND_CONTRACT_DIR / "theme.schema.json").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert frontend_text == backend_text
    assert json.loads(backend_text) == load_theme_schema()


def test_schema_parts_and_properties_match_parts_json() -> None:
    schema = load_theme_schema()
    parts_contract = load_parts_contract()

    schema_parts = schema["properties"]["parts"]["properties"]
    contract_parts = parts_contract["parts"]

    assert set(schema_parts.keys()) == set(contract_parts.keys())

    for part_name, part_def in contract_parts.items():
        schema_part_props = set(schema_parts[part_name]["properties"].keys())
        schema_style_props = schema_part_props - {"states"}
        contract_style_props = set(part_def["properties"])
        assert schema_style_props == contract_style_props, (
            f"Part {part_name!r}: schema has {sorted(schema_style_props)} "
            f"vs parts.json {sorted(contract_style_props)}"
        )


def test_schema_tokens_match_tokens_json() -> None:
    schema = load_theme_schema()
    tokens = load_tokens_contract()

    expected_names = set(tokens["color"])
    schema_token_names = set(schema["$defs"]["tokenName"]["enum"])
    schema_token_refs = set(schema["$defs"]["tokenRef"]["enum"])

    assert schema_token_names == expected_names
    assert schema_token_refs == {f"token:{name}" for name in expected_names}
