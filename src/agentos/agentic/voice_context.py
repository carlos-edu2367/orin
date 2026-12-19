"""Compact conversation-context assembly for live voice calls.

Live voice calls run on the full Pulse/Friend agent (with memories and tools intact),
but long-lived Pulse conversations can accumulate 70k–200k tokens of old compact
summaries (including 16k-token verbatim request dumps), 100+ uncompacted turns, and
rehydrated tool-call JSONs. Sending all of that on every spoken utterance pushes
time-to-first-audio past 8–12 seconds even on low-effort fast models.

This module bounds a voice call's historical context cleanly without dropping
continuity or memories:
- Long-term context: the rolling compact boundary summary narrative (without the
  64 KB verbatim user-request dump), capped to ``VOICE_COMPACT_SUMMARY_MAX_CHARS``.
- Mid-term context: a zero-latency deterministic digest of older uncompacted turns
  between the compact boundary and the recent window.
- Short-term context: the most recent conversational messages kept verbatim, plus
  the current user utterance completely untouched.
- Essential memories (user, project, and friend layers) are injected separately via
  ``memory_user_context`` and are never stripped here.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .compaction import COMPACTION_HEADING, strip_retained_user_requests_section

VOICE_REHYDRATION_BUDGET_TOKENS = 2_000
VOICE_COMPACT_SUMMARY_MAX_CHARS = 8_000
VOICE_MIDDLE_DIGEST_MAX_CHARS = 6_000
VOICE_RECENT_MESSAGES_LIMIT = 16
VOICE_RECENT_HISTORY_MAX_CHARS = 16_000
VOICE_MIDDLE_ENTRY_MAX_CHARS = 240
VOICE_MIDDLE_DIGEST_HEADING = "## Resumo compacto do histórico recente anterior (chamada de voz)"

_SPEAK_TAG_RE = re.compile(r"</?speak>", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _extract_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                if item.get("type") == "text":
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        parts.append(txt)
                elif item.get("type") in {"image", "image_url", "input_image"}:
                    parts.append("[imagem]")
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _collapse_snippet(text: str, *, max_chars: int = VOICE_MIDDLE_ENTRY_MAX_CHARS) -> str:
    cleaned = _SPEAK_TAG_RE.sub(" ", text or "")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 16:
        return cleaned[:max_chars]
    return f"{cleaned[: max_chars - 3].rstrip()}..."


def compact_voice_summary(
    summary_text: str,
    *,
    max_chars: int = VOICE_COMPACT_SUMMARY_MAX_CHARS,
) -> str:
    """Keep the narrative rolling summary for voice calls without the 64 KB verbatim dump."""
    raw = str(summary_text or "").strip()
    if not raw:
        return ""
    stripped = strip_retained_user_requests_section(raw).strip()
    if not stripped:
        stripped = raw
    if max_chars <= 0 or len(stripped) <= max_chars:
        return stripped
    marker = "\n...[trecho intermediário do resumo omitido para manter a chamada de voz ágil]...\n"
    avail = max(64, max_chars - len(marker))
    # Preserve both the opening framing (40%) and the latest rolled-up facts (60%).
    head_len = max(32, int(avail * 0.40))
    tail_len = max(32, avail - head_len)
    return f"{stripped[:head_len].rstrip()}{marker}{stripped[-tail_len:].lstrip()}"


def _build_middle_history_digest(
    middle_messages: Sequence[Mapping[str, Any]],
    *,
    max_chars: int = VOICE_MIDDLE_DIGEST_MAX_CHARS,
) -> str:
    """Fold older uncompacted turns into a concise, zero-LLM chronological bullet digest."""
    if not middle_messages or max_chars <= len(VOICE_MIDDLE_DIGEST_HEADING) + 32:
        return ""

    entries: list[str] = []
    for msg in middle_messages:
        role = str(msg.get("role") or "").strip().lower()
        if role not in {"user", "assistant"}:
            continue
        snippet = _collapse_snippet(_extract_plain_text(msg.get("content")))
        if not snippet:
            continue
        label = "Usuário" if role == "user" else "Orin"
        entries.append(f"- {label}: {snippet}")

    if not entries:
        return ""

    header = (
        f"{VOICE_MIDDLE_DIGEST_HEADING}\n"
        "Tópicos anteriores desta mesma conversa (mais antigos omitidos se excederem o limite; "
        "use `search_conversations` ou `recall` se precisar de algum detalhe específico):"
    )
    selected: list[str] = []
    used = len(header) + 1
    omitted = 0
    for line in reversed(entries):
        cost = len(line) + 1
        if used + cost <= max_chars:
            selected.append(line)
            used += cost
        else:
            omitted += 1

    if not selected:
        return ""

    selected.reverse()
    if omitted > 0:
        note = f"- ({omitted} mensagens intermediárias mais antigas resumidas pelo limite de latência de voz.)"
        if used + len(note) + 1 <= max_chars + 120:
            selected.insert(0, note)
    return f"{header}\n" + "\n".join(selected)


def _is_compaction_system_message(msg: Mapping[str, Any]) -> bool:
    if str(msg.get("role") or "").strip().lower() != "system":
        return False
    text = _extract_plain_text(msg.get("content")).lstrip()
    return text.startswith(COMPACTION_HEADING) or "Earlier conversation summary" in text[:160]


def _drop_leading_orphaned_tools(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    idx = 0
    while idx < len(messages):
        role = str(messages[idx].get("role") or "").strip().lower()
        if role == "tool":
            idx += 1
            continue
        break
    return messages[idx:]


def compact_voice_history(
    messages: Sequence[Mapping[str, Any]],
    *,
    max_summary_chars: int = VOICE_COMPACT_SUMMARY_MAX_CHARS,
    max_middle_digest_chars: int = VOICE_MIDDLE_DIGEST_MAX_CHARS,
    recent_messages_limit: int = VOICE_RECENT_MESSAGES_LIMIT,
    max_recent_chars: int = VOICE_RECENT_HISTORY_MAX_CHARS,
) -> list[dict[str, Any]]:
    """Bound a live voice turn's conversation history while preserving full continuity.

    Keeps:
    1. Any leading system/compaction summary message (stripped of ancient verbatim dumps
       and bounded to ``max_summary_chars``).
    2. A deterministic compact digest of older uncompacted messages between the summary
       and the verbatim recent window (bounded to ``max_middle_digest_chars``).
    3. Up to ``recent_messages_limit`` recent messages verbatim (bounded to
       ``max_recent_chars``), without orphaned leading ``tool`` results.
    4. The current user turn completely untouched.
    """
    if not messages:
        return []

    items = [dict(m) for m in messages]

    # Locate the current user utterance (last real user message) so it is never dropped or clipped.
    pinned_idx: int | None = None
    for i in range(len(items) - 1, -1, -1):
        if str(items[i].get("role") or "").strip().lower() == "user":
            pinned_idx = i
            break

    if pinned_idx is None:
        return items

    leading_system: list[dict[str, Any]] = []
    body_start = 0
    while body_start < pinned_idx and str(items[body_start].get("role") or "").strip().lower() == "system":
        sys_msg = dict(items[body_start])
        if _is_compaction_system_message(sys_msg):
            sys_msg["content"] = compact_voice_summary(
                _extract_plain_text(sys_msg.get("content")),
                max_chars=max_summary_chars,
            )
        leading_system.append(sys_msg)
        body_start += 1

    prior_body = items[body_start:pinned_idx]
    tail_from_pinned = items[pinned_idx:]

    if not prior_body:
        return leading_system + tail_from_pinned

    # Select the verbatim recent window from the end of prior_body, honoring both count and char budget.
    recent_cap = max(2, int(recent_messages_limit))
    recent_budget = max(2_000, int(max_recent_chars))
    kept_recent_rev: list[dict[str, Any]] = []
    used_recent_chars = 0
    split_idx = len(prior_body)

    for idx in range(len(prior_body) - 1, -1, -1):
        if len(kept_recent_rev) >= recent_cap:
            break
        cand = prior_body[idx]
        cand_chars = len(_extract_plain_text(cand.get("content")))
        if cand.get("tool_calls"):
            cand_chars += len(str(cand.get("tool_calls")))
        if kept_recent_rev and used_recent_chars + cand_chars > recent_budget:
            break
        kept_recent_rev.append(cand)
        used_recent_chars += cand_chars
        split_idx = idx

    kept_recent_rev.reverse()
    middle_slice = prior_body[:split_idx]
    cleaned_recent = _drop_leading_orphaned_tools(kept_recent_rev)
    if len(cleaned_recent) < len(kept_recent_rev):
        dropped_count = len(kept_recent_rev) - len(cleaned_recent)
        middle_slice = prior_body[: split_idx + dropped_count]

    out: list[dict[str, Any]] = list(leading_system)
    if middle_slice:
        digest = _build_middle_history_digest(
            middle_slice,
            max_chars=max_middle_digest_chars,
        )
        if digest:
            out.append({"role": "system", "content": digest})

    out.extend(cleaned_recent)
    out.extend(tail_from_pinned)
    return out


__all__ = [
    "VOICE_COMPACT_SUMMARY_MAX_CHARS",
    "VOICE_MIDDLE_DIGEST_HEADING",
    "VOICE_MIDDLE_DIGEST_MAX_CHARS",
    "VOICE_RECENT_HISTORY_MAX_CHARS",
    "VOICE_RECENT_MESSAGES_LIMIT",
    "VOICE_REHYDRATION_BUDGET_TOKENS",
    "compact_voice_history",
    "compact_voice_summary",
]
