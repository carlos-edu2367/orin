"""Unit tests for Discord turn delivery reliability (Bug A).

Covers:
1. Queued turn when `_await_turn_with_typing` times out: never sends a fake
   `✅ Execução concluída.`, registers deferred delivery, and delivers the real
   response exactly once with the original `reply_to_message_id` upon completion.
2. Running turn (with partial text and prior turn assistant messages) when
   `_await_turn_with_typing` times out: never sends a fake completion, partial
   text, or stolen prior-turn reply; delivers the real final reply when done.
3. Failed turn without text where `error_code` only lives in `activities`
   (`turn.failed`): never sends `✅`, sends `⚠️` warning containing `error_code`.
4. Failed turn WITH partial text (`msg 2856` case): preserves partial text and
   appends clear failure warning with `error_code`, never `✅`.
5. Cancelled turn without text: never sends `✅`, sends cancelled status (`🛑`).
6. Deduplication: delivering the same completed `turn_id` twice sends only 1
   Discord message.
7. `SessionWatchCoordinator.tick()` fallback dispatch for completed deferred
   deliveries without duplication.
8. `waiting_user` is NOT permanently marked delivered so an in-place resumed
   turn reaching `completed` still delivers its final response.
9. Deferred delivery on a Pulse route resolves the Pulse runner REST client.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from agentos.discord.bridge_service import DiscordBridgeService, _PendingTurnDelivery, _UserDiscordRunner


class _FakeRestClient:
    """Minimal async Discord REST spy."""

    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []
        self.typing_channels: list[str] = []
        self._seq = 1000

    async def trigger_typing(self, channel_id: str) -> None:
        self.typing_channels.append(channel_id)

    async def send_message(
        self,
        channel_id: str,
        *,
        content: str | None = None,
        embeds: Any = None,
        components: Any = None,
        files: Any = None,
        reply_to_message_id: str | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        record = {
            "id": str(self._seq),
            "channel_id": channel_id,
            "content": content,
            "embeds": embeds,
            "components": components,
            "files": files,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent_messages.append(record)
        return {"id": record["id"], "channel_id": channel_id}

    async def aclose(self) -> None:
        return None


def _make_bridge(
    chat_store: Any,
    *,
    locale: str = "pt-BR",
    turn_poll_interval_seconds: float = 0.02,
    deferred_turn_wait_timeout_seconds: float = 10.0,
) -> DiscordBridgeService:
    discord_store = MagicMock()
    discord_store.list_open_watches.return_value = []
    discord_store.purge_expired_bindings.return_value = 0
    bridge = DiscordBridgeService(
        discord_store=discord_store,
        chat_application=chat_store,
        turn_poll_interval_seconds=turn_poll_interval_seconds,
        deferred_turn_wait_timeout_seconds=deferred_turn_wait_timeout_seconds,
    )
    bridge._ui_locale_for = lambda _uid: locale  # type: ignore[method-assign]
    bridge._collect_outgoing_files_with_tokens = lambda **_kw: ([], [])  # type: ignore[method-assign]
    return bridge


def _assert_no_fake_done(messages: list[dict[str, Any]]) -> None:
    for msg in messages:
        content = str(msg.get("content") or "")
        assert "✅" not in content
        assert "Execução concluída" not in content
        assert "Execution completed" not in content


@pytest.mark.anyio
async def test_queued_turn_after_await_timeout_defers_and_delivers_real_reply_once() -> None:
    conv_state: dict[str, Any] = {
        "conversation_id": "conv_friend_1",
        "state": "queued",
        "turns": [
            {"turn_id": "turn_old", "state": "completed", "assistant_message_id": "msg_old"},
            {"turn_id": "turn_q1", "state": "queued", "assistant_message_id": "msg_q1"},
        ],
        "messages": [
            {"message_id": "msg_old", "turn_id": "turn_old", "role": "assistant", "content": "Resposta antiga"},
            {"message_id": "msg_q1", "turn_id": "turn_q1", "role": "assistant", "content": ""},
        ],
        "activities": [],
    }
    chat_store = MagicMock()
    chat_store.get.side_effect = lambda _cid, _uid: dict(conv_state)

    bridge = _make_bridge(chat_store, locale="pt-BR")
    bridge._turn_wait_timeout = 0.05
    rest = _FakeRestClient()

    timed_out_conv = await bridge._await_turn_with_typing(
        user_id="user_1",
        conversation_id="conv_friend_1",
        turn_id="turn_q1",
        channel_id="chan_1",
        rest_client=rest,  # type: ignore[arg-type]
    )
    assert timed_out_conv["turns"][-1]["state"] == "queued"

    await bridge._deliver_friend_turn_response(
        user_id="user_1",
        friend_conversation_id="conv_friend_1",
        turn_id="turn_q1",
        conversation_snapshot=timed_out_conv,
        channel_id="chan_1",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="orig_msg_999",
    )

    # Must NOT send fake completion or stolen message; must register deferred delivery
    assert rest.sent_messages == []
    assert "turn_q1" in bridge._pending_turn_deliveries

    # Later, the queued turn finishes with the real assistant response
    conv_state["state"] = "completed"
    conv_state["turns"] = [
        {"turn_id": "turn_old", "state": "completed", "assistant_message_id": "msg_old"},
        {"turn_id": "turn_q1", "state": "completed", "assistant_message_id": "msg_q1"},
    ]
    conv_state["messages"] = [
        {"message_id": "msg_old", "turn_id": "turn_old", "role": "assistant", "content": "Resposta antiga"},
        {"message_id": "msg_q1", "turn_id": "turn_q1", "role": "assistant", "content": "Resposta real do turno na fila!"},
    ]

    await bridge.wait_background_tasks(user_id="user_1", timeout=2.0)

    assert len(rest.sent_messages) == 1
    sent = rest.sent_messages[0]
    assert sent["content"] == "Resposta real do turno na fila!"
    assert sent["reply_to_message_id"] == "orig_msg_999"
    assert "turn_q1" not in bridge._pending_turn_deliveries
    assert bridge._is_turn_delivered("turn_q1")


@pytest.mark.anyio
async def test_running_turn_with_partial_and_prior_reply_does_not_leak_before_completion() -> None:
    conv_state: dict[str, Any] = {
        "conversation_id": "conv_friend_2",
        "state": "running",
        "turns": [
            {"turn_id": "turn_prev", "state": "completed", "assistant_message_id": "msg_prev"},
            {"turn_id": "turn_run_2", "state": "running", "assistant_message_id": "msg_run_2"},
        ],
        "messages": [
            {"message_id": "msg_prev", "turn_id": "turn_prev", "role": "assistant", "content": "Texto do turno anterior"},
            {"message_id": "msg_run_2", "turn_id": "turn_run_2", "role": "assistant", "content": "Rascunho parcial..."},
        ],
        "activities": [],
    }
    chat_store = MagicMock()
    chat_store.get.side_effect = lambda _cid, _uid: dict(conv_state)

    bridge = _make_bridge(chat_store, locale="pt-BR")
    bridge._turn_wait_timeout = 0.05
    rest = _FakeRestClient()

    timed_out_conv = await bridge._await_turn_with_typing(
        user_id="user_2",
        conversation_id="conv_friend_2",
        turn_id="turn_run_2",
        channel_id="chan_2",
        rest_client=rest,  # type: ignore[arg-type]
    )

    await bridge._deliver_friend_turn_response(
        user_id="user_2",
        friend_conversation_id="conv_friend_2",
        turn_id="turn_run_2",
        conversation_snapshot=timed_out_conv,
        channel_id="chan_2",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="orig_msg_200",
    )

    # While running, nothing is sent (neither fake done, nor partial draft, nor previous turn text)
    assert rest.sent_messages == []
    assert "turn_run_2" in bridge._pending_turn_deliveries

    # Now complete the turn with final content
    conv_state["state"] = "completed"
    conv_state["turns"] = [
        {"turn_id": "turn_prev", "state": "completed", "assistant_message_id": "msg_prev"},
        {"turn_id": "turn_run_2", "state": "completed", "assistant_message_id": "msg_run_2"},
    ]
    conv_state["messages"] = [
        {"message_id": "msg_prev", "turn_id": "turn_prev", "role": "assistant", "content": "Texto do turno anterior"},
        {"message_id": "msg_run_2", "turn_id": "turn_run_2", "role": "assistant", "content": "Resposta final consolidada."},
    ]

    await bridge.wait_background_tasks(user_id="user_2", timeout=2.0)

    assert len(rest.sent_messages) == 1
    assert rest.sent_messages[0]["content"] == "Resposta final consolidada."
    assert rest.sent_messages[0]["reply_to_message_id"] == "orig_msg_200"
    _assert_no_fake_done(rest.sent_messages)


@pytest.mark.anyio
async def test_failed_turn_empty_text_reads_error_code_from_activities() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    snapshot = {
        "conversation_id": "conv_fail_1",
        "state": "failed",
        "turns": [
            {"turn_id": "turn_prev", "state": "failed", "assistant_message_id": "msg_p"},
            {"turn_id": "turn_fail_1", "state": "failed", "assistant_message_id": "msg_f1"},
        ],
        "messages": [
            {"message_id": "msg_p", "turn_id": "turn_prev", "role": "assistant", "content": "Outro turno"},
            {"message_id": "msg_f1", "turn_id": "turn_fail_1", "role": "assistant", "content": ""},
        ],
        "activities": [
            {
                "event_type": "turn.failed",
                "turn_id": "turn_prev",
                "summary": "Erro antigo",
                "payload": {"error_code": "OLD_UNRELATED_ERROR"},
            },
            {
                "event_type": "turn.failed",
                "turn_id": "turn_fail_1",
                "summary": "Prazo de execução excedido",
                "payload": {"error_code": "EXECUTION_DEADLINE_EXCEEDED"},
            },
        ],
    }

    await bridge._deliver_friend_turn_response(
        user_id="user_3",
        friend_conversation_id="conv_fail_1",
        turn_id="turn_fail_1",
        conversation_snapshot=snapshot,
        channel_id="chan_3",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_3",
    )

    assert len(rest.sent_messages) == 1
    _assert_no_fake_done(rest.sent_messages)
    content = str(rest.sent_messages[0]["content"] or "")
    assert content.startswith("⚠️")
    assert "EXECUTION_DEADLINE_EXCEEDED" in content
    assert "OLD_UNRELATED_ERROR" not in content
    assert "Outro turno" not in content


@pytest.mark.anyio
async def test_failed_turn_with_partial_text_preserves_text_and_appends_failure_notice() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    # Reproduces production msg 2856: partial assistant text + failed turn with error_code in activities
    snapshot = {
        "conversation_id": "conv_fail_2856",
        "state": "failed",
        "turns": [
            {"turn_id": "turn_2856", "state": "failed", "assistant_message_id": "msg_2856"},
        ],
        "messages": [
            {
                "message_id": "msg_2856",
                "turn_id": "turn_2856",
                "role": "assistant",
                "content": "Já analisei os primeiros arquivos do repositório.",
            },
        ],
        "activities": [
            {
                "event_type": "turn.failed",
                "turn_id": "turn_2856",
                "summary": "Deadline exceeded",
                "payload": {"error_code": "EXECUTION_DEADLINE_EXCEEDED"},
            },
        ],
    }

    await bridge._deliver_friend_turn_response(
        user_id="user_4",
        friend_conversation_id="conv_fail_2856",
        turn_id="turn_2856",
        conversation_snapshot=snapshot,
        channel_id="chan_4",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_2856",
    )

    assert len(rest.sent_messages) == 1
    _assert_no_fake_done(rest.sent_messages)
    content = str(rest.sent_messages[0]["content"] or "")
    assert "Já analisei os primeiros arquivos do repositório." in content
    assert "⚠️" in content
    assert "EXECUTION_DEADLINE_EXCEEDED" in content


@pytest.mark.anyio
async def test_cancelled_turn_without_text_sends_cancelled_status_not_done() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    snapshot = {
        "conversation_id": "conv_cancel_1",
        "state": "cancelled",
        "turns": [
            {"turn_id": "turn_cancel_1", "state": "cancelled", "assistant_message_id": "msg_c1"},
        ],
        "messages": [
            {"message_id": "msg_c1", "turn_id": "turn_cancel_1", "role": "assistant", "content": ""},
        ],
        "activities": [],
    }

    await bridge._deliver_friend_turn_response(
        user_id="user_5",
        friend_conversation_id="conv_cancel_1",
        turn_id="turn_cancel_1",
        conversation_snapshot=snapshot,
        channel_id="chan_5",
        rest_client=rest,  # type: ignore[arg-type]
    )

    assert len(rest.sent_messages) == 1
    _assert_no_fake_done(rest.sent_messages)
    content = str(rest.sent_messages[0]["content"] or "")
    assert content == "🛑 Cancelado."


@pytest.mark.anyio
async def test_duplicate_delivery_for_same_completed_turn_id_sends_only_once() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    snapshot = {
        "conversation_id": "conv_dedup_1",
        "state": "completed",
        "turns": [
            {"turn_id": "turn_dedup_1", "state": "completed", "assistant_message_id": "msg_d1"},
        ],
        "messages": [
            {"message_id": "msg_d1", "turn_id": "turn_dedup_1", "role": "assistant", "content": "Entrega única!"},
        ],
        "activities": [],
    }

    await bridge._deliver_friend_turn_response(
        user_id="user_6",
        friend_conversation_id="conv_dedup_1",
        turn_id="turn_dedup_1",
        conversation_snapshot=snapshot,
        channel_id="chan_6",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_6",
    )
    await bridge._deliver_friend_turn_response(
        user_id="user_6",
        friend_conversation_id="conv_dedup_1",
        turn_id="turn_dedup_1",
        conversation_snapshot=snapshot,
        channel_id="chan_6",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_6",
    )

    assert len(rest.sent_messages) == 1
    assert rest.sent_messages[0]["content"] == "Entrega única!"


@pytest.mark.anyio
async def test_watch_coordinator_tick_dispatches_completed_pending_delivery_once() -> None:
    conv_state: dict[str, Any] = {
        "conversation_id": "conv_tick_1",
        "state": "completed",
        "turns": [
            {"turn_id": "turn_tick_1", "state": "completed", "assistant_message_id": "msg_t1"},
        ],
        "messages": [
            {"message_id": "msg_t1", "turn_id": "turn_tick_1", "role": "assistant", "content": "Entregue pelo tick"},
        ],
        "activities": [],
    }
    chat_store = MagicMock()
    chat_store.get.side_effect = lambda _cid, _uid: dict(conv_state)

    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    # Register pending delivery while simulating a dead/unstarted watcher task
    bridge._pending_turn_deliveries["turn_tick_1"] = _PendingTurnDelivery(
        user_id="user_7",
        friend_conversation_id="conv_tick_1",
        turn_id="turn_tick_1",
        channel_id="chan_7",
        rest_client=rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_7",
    )

    await bridge.watch_coordinator.tick(user_id="user_7")
    await bridge.watch_coordinator.tick(user_id="user_7")

    assert len(rest.sent_messages) == 1
    assert rest.sent_messages[0]["content"] == "Entregue pelo tick"
    assert rest.sent_messages[0]["reply_to_message_id"] == "msg_in_7"
    assert "turn_tick_1" not in bridge._pending_turn_deliveries


@pytest.mark.anyio
async def test_waiting_user_does_not_block_later_completed_delivery_for_same_turn() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    bridge._inspect_conversation_by_id = MagicMock(return_value={"pending_block": None})  # type: ignore[method-assign]
    rest = _FakeRestClient()

    waiting_snapshot = {
        "conversation_id": "conv_wait_1",
        "state": "waiting_user",
        "turns": [
            {"turn_id": "turn_w1", "state": "waiting_user", "assistant_message_id": "msg_w1"},
        ],
        "messages": [
            {"message_id": "msg_w1", "turn_id": "turn_w1", "role": "assistant", "content": "Posso prosseguir?"},
        ],
        "activities": [],
    }
    await bridge._deliver_friend_turn_response(
        user_id="user_8",
        friend_conversation_id="conv_wait_1",
        turn_id="turn_w1",
        conversation_snapshot=waiting_snapshot,
        channel_id="chan_8",
        rest_client=rest,  # type: ignore[arg-type]
    )

    assert len(rest.sent_messages) == 1
    assert rest.sent_messages[0]["content"] == "Posso prosseguir?"
    assert not bridge._is_turn_delivered("turn_w1")

    # Same turn resumes in-place and completes
    completed_snapshot = {
        "conversation_id": "conv_wait_1",
        "state": "completed",
        "turns": [
            {"turn_id": "turn_w1", "state": "completed", "assistant_message_id": "msg_w1"},
        ],
        "messages": [
            {"message_id": "msg_w1", "turn_id": "turn_w1", "role": "assistant", "content": "Tudo pronto após sua aprovação!"},
        ],
        "activities": [],
    }
    await bridge._deliver_friend_turn_response(
        user_id="user_8",
        friend_conversation_id="conv_wait_1",
        turn_id="turn_w1",
        conversation_snapshot=completed_snapshot,
        channel_id="chan_8",
        rest_client=rest,  # type: ignore[arg-type]
    )

    assert len(rest.sent_messages) == 2
    assert rest.sent_messages[1]["content"] == "Tudo pronto após sua aprovação!"
    assert bridge._is_turn_delivered("turn_w1")


@pytest.mark.anyio
async def test_deferred_delivery_uses_pulse_runner_rest_client_when_available() -> None:
    conv_state: dict[str, Any] = {
        "conversation_id": "conv_pulse_1",
        "state": "queued",
        "turns": [
            {"turn_id": "turn_p1", "state": "queued", "assistant_message_id": "msg_p1"},
        ],
        "messages": [
            {"message_id": "msg_p1", "turn_id": "turn_p1", "role": "assistant", "content": ""},
        ],
        "activities": [],
    }
    chat_store = MagicMock()
    chat_store.get.side_effect = lambda _cid, _uid: dict(conv_state)

    bridge = _make_bridge(chat_store, locale="pt-BR")
    initial_rest = _FakeRestClient()
    pulse_rest = _FakeRestClient()
    bridge._pulse_runners[("user_9", "pulse_alpha")] = _UserDiscordRunner(
        user_id="user_9",
        config=MagicMock(),
        rest_client=pulse_rest,  # type: ignore[arg-type]
        gateway_client=MagicMock(),
        pulse_id="pulse_alpha",
    )

    await bridge._deliver_friend_turn_response(
        user_id="user_9",
        friend_conversation_id="conv_pulse_1",
        turn_id="turn_p1",
        conversation_snapshot=dict(conv_state),
        channel_id="chan_pulse",
        rest_client=initial_rest,  # type: ignore[arg-type]
        reply_to_message_id="msg_in_pulse",
        route_pulse_id="pulse_alpha",
    )

    assert initial_rest.sent_messages == []
    assert pulse_rest.sent_messages == []

    conv_state["state"] = "completed"
    conv_state["turns"] = [
        {"turn_id": "turn_p1", "state": "completed", "assistant_message_id": "msg_p1"},
    ]
    conv_state["messages"] = [
        {"message_id": "msg_p1", "turn_id": "turn_p1", "role": "assistant", "content": "Resposta via Pulse!"},
    ]

    # Wait for pulse runner task to finish
    await bridge.wait_background_tasks(user_id="user_9", timeout=2.0)

    assert initial_rest.sent_messages == []
    assert len(pulse_rest.sent_messages) == 1
    assert pulse_rest.sent_messages[0]["content"] == "Resposta via Pulse!"
    assert pulse_rest.sent_messages[0]["reply_to_message_id"] == "msg_in_pulse"


@pytest.mark.anyio
async def test_never_steals_previous_turn_assistant_message_when_current_turn_has_no_message() -> None:
    chat_store = MagicMock()
    bridge = _make_bridge(chat_store, locale="pt-BR")
    rest = _FakeRestClient()

    snapshot = {
        "conversation_id": "conv_nosteal_1",
        "state": "completed",
        "turns": [
            {"turn_id": "turn_1", "state": "completed", "assistant_message_id": "msg_1"},
            {"turn_id": "turn_2", "state": "completed"},
        ],
        "messages": [
            {"message_id": "msg_1", "turn_id": "turn_1", "role": "assistant", "content": "Resposta confidencial do turno 1"},
        ],
        "activities": [],
    }

    await bridge._deliver_friend_turn_response(
        user_id="user_10",
        friend_conversation_id="conv_nosteal_1",
        turn_id="turn_2",
        conversation_snapshot=snapshot,
        channel_id="chan_10",
        rest_client=rest,  # type: ignore[arg-type]
    )

    assert len(rest.sent_messages) == 1
    content = str(rest.sent_messages[0]["content"] or "")
    assert "Resposta confidencial do turno 1" not in content
    assert content == "✅ Execução concluída."
