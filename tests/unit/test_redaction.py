"""W7 (W0-R11) & Onda 2 (R-20): secrets never leave through a sink."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.agentic.tools._shared import sanitize_page_text
from agentos.mcp.file_servers import redact_secret_values
from agentos.redaction import EMAIL_REDACTED, REDACTED, luhn_valid, redact_text, redact_value

_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "redaction-cases.json"
_SHARED_CASES = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))


def test_shared_fixture_has_at_least_65_cases() -> None:
    assert len(_SHARED_CASES) >= 65


@pytest.mark.parametrize("case", _SHARED_CASES, ids=lambda item: item["name"])
def test_shared_redaction_fixture(case: dict) -> None:
    actual = redact_text(case["input"], keep_ids=False, mask_emails=case["mask_emails"])
    assert actual == case["redacted"]

    actual_keep_ids = redact_text(case["input"], keep_ids=True, mask_emails=case["mask_emails"])
    assert actual_keep_ids == case["redacted_keeping_ids"]

    # Idempotency
    assert redact_text(actual, keep_ids=False, mask_emails=case["mask_emails"]) == actual


@pytest.mark.parametrize("text, secret", [
    ("GITHUB_TOKEN=ghp_0123456789abcdefghijABCD curl https://api.github.com", "ghp_0123456789abcdefghijABCD"),
    ("export DB_PASSWORD='hunter2 two' && run", "hunter2 two"),
    ('{"api_key": "abc123xyz"}', "abc123xyz"),
    ("curl -H 'Authorization: Bearer abcdefghijklmnop' x", "abcdefghijklmnop"),
    ("mysql --password=s3cr3t -u root", "s3cr3t"),
    ("git clone https://carlos:tok3nvalue@github.com/x/y", "tok3nvalue"),
    ("key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV in the text", "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV"),
    ("AWS AKIAABCDEFGHIJKLMNOP here", "AKIAABCDEFGHIJKLMNOP"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
    ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIx.SflKxwRJSMeKKF2QT4", "SflKxwRJSMeKKF2QT4"),
])
def test_secrets_are_redacted(text: str, secret: str) -> None:
    redacted = redact_text(text)
    assert secret not in redacted and REDACTED in redacted


@pytest.mark.parametrize("text", ["git status", "ls -la src/agentos", "pytest -q tests/unit", "echo hello world", "path=src/a.py"])
def test_ordinary_text_is_kept(text: str) -> None:
    assert redact_text(text) == text


def test_luhn_and_card_masking() -> None:
    assert luhn_valid("4111-1111-1111-1111") is True
    assert luhn_valid("4111 1111 1111 1112") is False
    assert luhn_valid("0000000000000000") is False
    assert luhn_valid("123456789012") is False
    assert redact_text("card 4111-1111-1111-1111") == f"card {REDACTED}"
    assert redact_text("id 1234567890123456") == "id 1234567890123456"
    assert redact_text("card 4111-1111-1111-1111", mask_cards=False) == "card 4111-1111-1111-1111"


def test_url_query_sig_and_signal_distinction() -> None:
    assert redact_text("https://cdn.example.com/a?x=1&sig=abc987") == f"https://cdn.example.com/a?x=1&sig={REDACTED}"
    assert redact_text("signal=1 signature=abc") == "signal=1 signature=abc"


def test_email_masking_opt_in() -> None:
    text = "send to alice@example.com"
    assert redact_text(text) == text
    assert redact_text(text, mask_emails=True) == f"send to {EMAIL_REDACTED}"


def test_sanitize_page_text_delegates_to_unified_redactor() -> None:
    sample = (
        "ghp_0123456789abcdefghijABCD "
        "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV "
        "AKIAABCDEFGHIJKLMNOP"
    )
    cleaned = sanitize_page_text(sample)
    assert "ghp_0123456789abcdefghijABCD" not in cleaned
    assert "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUV" not in cleaned
    assert "AKIAABCDEFGHIJKLMNOP" not in cleaned
    assert cleaned == f"{REDACTED} {REDACTED} {REDACTED}"


def test_redact_secret_values_also_applies_unified_redaction() -> None:
    raw = "failed with my-literal-secret and ghp_0123456789abcdefghijABCD"
    cleaned = redact_secret_values(raw, ["my-literal-secret"])
    assert "my-literal-secret" not in cleaned
    assert "ghp_0123456789abcdefghijABCD" not in cleaned
    assert "***" in cleaned and REDACTED in cleaned


def test_mappings_hide_secret_keys_env_and_headers() -> None:
    value = {
        "command": "TOKEN=abcdefgh123 make",
        "env": {"PATH": "/usr/bin", "ANYTHING": "visible?"},
        "headers": {"X-Custom": "v"},
        "nested": [{"client_secret": "s"}, {"name": "kept"}],
        "enabled": True,
    }
    result = redact_value(value)
    assert "abcdefgh123" not in result["command"]
    assert result["env"] == {"PATH": REDACTED, "ANYTHING": REDACTED}
    assert result["headers"] == {"X-Custom": REDACTED}
    assert result["nested"] == [{"client_secret": REDACTED}, {"name": "kept"}]
    assert result["enabled"] is True and value["env"]["PATH"] == "/usr/bin"  # the input is not changed


def test_too_deep_is_redacted() -> None:
    deep: dict = {}
    current = deep
    for _ in range(40):
        current["x"] = {}
        current = current["x"]
    current["y"] = "z"
    assert REDACTED in repr(redact_value(deep))
