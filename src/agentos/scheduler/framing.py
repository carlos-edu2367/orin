"""Prompt framing for scheduled turns (R-08).

Adds a clear Portuguese firing preamble and unsupervised execution guidance when
assembling prompt history for a scheduled turn, without mutating stored messages.
"""
from __future__ import annotations

from typing import Any

FRAMED_SCHEDULE_SOURCES = frozenset({"user", "cron"})

SCHEDULED_FIRING_PREFIX = (
    "Esta é uma execução agendada acontecendo agora.\n"
    "Execute a instrução abaixo neste turno.\n"
    "Não crie, liste nem altere agendamentos a menos que a instrução peça.\n"
    "\n"
    "Ninguém está acompanhando esta execução ao vivo: não faça perguntas no meio do trabalho. "
    "Ao final, entregue um relatório objetivo com: resultado obtido, o que não pôde ser confirmado, "
    "perguntas abertas (se houver) e alterações realizadas.\n"
    "\n"
    "Instrução agendada:"
)


def frame_scheduled_turn_history(
    history: list[dict[str, Any]],
    *,
    schedule_id: str | None,
    schedule_source: str | None,
    is_goal_turn: bool = False,
) -> list[dict[str, Any]]:
    """Return prompt history with scheduled-turn framing on the latest user message.

    Non-scheduled turns, ``/goal`` pipeline turns, and ephemeral sources
    (``wakeup``, ``monitor``, ``subagent``) are returned untouched.
    Input list and message dicts are never mutated in place.
    """
    if not schedule_id or is_goal_turn:
        return history
    effective_source = (schedule_source or "user").strip() or "user"
    if effective_source not in FRAMED_SCHEDULE_SOURCES:
        return history

    target_index: int | None = None
    for idx in range(len(history) - 1, -1, -1):
        if history[idx].get("role") == "user":
            target_index = idx
            break
    if target_index is None:
        return history

    original = history[target_index]
    content = original.get("content")
    prefix = f"{SCHEDULED_FIRING_PREFIX}\n"

    if isinstance(content, str):
        if content.startswith(SCHEDULED_FIRING_PREFIX):
            return history
        updated_content: Any = f"{prefix}{content}"
    elif isinstance(content, list):
        new_blocks: list[Any] = []
        framed = False
        for block in content:
            if not framed and isinstance(block, dict) and block.get("type") == "text":
                existing_text = str(block.get("text") or "")
                if existing_text.startswith(SCHEDULED_FIRING_PREFIX):
                    return history
                cloned_block = dict(block)
                cloned_block["text"] = f"{prefix}{existing_text}"
                new_blocks.append(cloned_block)
                framed = True
            else:
                new_blocks.append(dict(block) if isinstance(block, dict) else block)
        if not framed:
            new_blocks.insert(0, {"type": "text", "text": prefix})
        updated_content = new_blocks
    else:
        return history

    out = list(history)
    updated_message = dict(original)
    updated_message["content"] = updated_content
    out[target_index] = updated_message
    return out


__all__ = [
    "FRAMED_SCHEDULE_SOURCES",
    "SCHEDULED_FIRING_PREFIX",
    "frame_scheduled_turn_history",
]
