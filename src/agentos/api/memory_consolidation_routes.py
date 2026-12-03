"""HTTP routes for manual and observable autoDream memory consolidation (Onda 2 / R-33)."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from agentos.api.security import AuthenticatedPrincipal
from agentos.memory.consolidation import ConsolidationState, MemoryConsolidator
from agentos.settings import load_effective_settings

logger = logging.getLogger(__name__)


def _consolidation_state(services: Any) -> ConsolidationState:
    custom = getattr(services, "memory_consolidation_state", None)
    if isinstance(custom, ConsolidationState):
        return custom
    return ConsolidationState()


def _load_memory_flags(services: Any) -> tuple[bool, bool]:
    """Return ``(auto_dream_enabled, auto_memory_enabled)`` from effective settings."""
    try:
        ws = getattr(services, "workspace_root", None)
        settings = load_effective_settings(ws or ".", trusted=False)
        from agentos.agentic.loop_settings import operator_value

        auto_dream = bool(operator_value(settings, "autoDreamEnabled") is True)
        auto_memory = operator_value(settings, "autoMemoryEnabled") is not False
        return auto_dream, auto_memory
    except Exception:
        return False, True


def _format_status(services: Any, state: ConsolidationState, user_id: str) -> dict[str, Any]:
    auto_dream, auto_memory = _load_memory_flags(services)
    raw = state.status(user_id)
    last_status = str(raw.get("status") or "idle")
    return {
        "enabled": auto_dream,
        "auto_memory_enabled": auto_memory,
        "status": last_status,
        "last_run_at": raw.get("last_run"),
        "last_run": raw.get("last_run"),
        "in_flight_until": raw.get("in_flight_until"),
        "last_status": last_status,
        "last_error": raw.get("last_error"),
        "last_memories_proposed": int(raw.get("last_memories_proposed") or 0),
        "last_skills_proposed": int(raw.get("last_skills_proposed") or 0),
        "last_conversations_processed": int(raw.get("last_conversations_processed") or 0),
        "last_conversations_tainted": int(raw.get("last_conversations_tainted") or 0),
        "last_trigger_source": raw.get("last_trigger_source"),
        "turns_since_last_run": int(raw.get("turns") or 0),
        "turns": int(raw.get("turns") or 0),
    }


def _latest_eligible_conversation(services: Any, user_id: str) -> dict[str, Any] | None:
    chat_app = getattr(services, "conversation_application", None)
    chat_store = getattr(chat_app, "store", chat_app)
    engine = getattr(chat_store, "_engine", None)
    if engine is None:
        return None
    try:
        import sqlalchemy as sa
        from agentos.persistence.postgres.schema import (
            conversation_turns,
            provider_configurations,
            provider_model_catalog,
        )

        with engine.connect() as conn:
            row = conn.execute(
                sa.select(conversation_turns)
                .where(
                    conversation_turns.c.user_id == user_id,
                    conversation_turns.c.state == "completed",
                )
                .order_by(conversation_turns.c.id.desc())
                .limit(1)
            ).mappings().first()
            if row is None:
                return None
            turn = dict(row)
            if turn.get("provider") and turn.get("model_id"):
                return turn
            prov_row = conn.execute(
                sa.select(provider_configurations.c.provider)
                .where(
                    provider_configurations.c.user_id == user_id,
                    provider_configurations.c.enabled.is_(True),
                )
                .limit(1)
            ).mappings().first()
            if prov_row is None:
                return None
            provider = str(prov_row["provider"])
            model_row = conn.execute(
                sa.select(provider_model_catalog.c.model_id)
                .where(provider_model_catalog.c.provider == provider)
                .limit(1)
            ).mappings().first()
            if model_row is None:
                return None
            turn["provider"] = provider
            turn["model_id"] = str(model_row["model_id"])
            return turn
    except Exception:
        return None


def register_memory_consolidation_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    """Register ``POST /v1/memory/consolidate`` and ``GET /v1/memory/consolidate/status``."""

    @app.get("/v1/memory/consolidate/status")
    async def get_memory_consolidation_status(request: Request) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="memory.list",
                resource_id=None,
                purpose="memory.consolidate.status",
            )
            state = _consolidation_state(services)
            return _format_status(services, state, principal.user_id)

        payload = await run_in_threadpool(_sync)
        return JSONResponse(payload)

    @app.post("/v1/memory/consolidate")
    async def trigger_memory_consolidation(request: Request) -> JSONResponse:
        def _sync() -> tuple[int, dict[str, Any]]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="memory.write",
                resource_id=None,
                purpose="memory.consolidate",
            )
            services.security.check_rate_limit(
                principal,
                action="memory.consolidate",
                origin=request.headers.get("origin"),
            )
            _auto_dream, auto_memory = _load_memory_flags(services)
            if not auto_memory:
                return 409, {
                    "error": {
                        "code": "AUTO_MEMORY_DISABLED",
                        "message": "Memória automática está desativada nas configurações.",
                    }
                }

            state = _consolidation_state(services)
            custom_runner = getattr(services, "memory_consolidation_runner", None)
            latest_turn: dict[str, Any] | None = None
            if custom_runner is None:
                latest_turn = _latest_eligible_conversation(services, principal.user_id)
                if latest_turn is None:
                    return 422, {
                        "error": {
                            "code": "NO_ELIGIBLE_CONVERSATION",
                            "message": "Nenhuma conversa concluída com provedor ativo foi encontrada para análise.",
                        }
                    }

            if not state.reserve_run(principal.user_id, lock_seconds=300, force=True):
                return 202, {
                    "accepted": True,
                    "already_running": True,
                    **_format_status(services, state, principal.user_id),
                }

            def _worker() -> None:
                try:
                    if callable(custom_runner):
                        result = custom_runner(principal.user_id)
                        mem_count = int((result or {}).get("memories_proposed", 0)) if isinstance(result, dict) else 0
                        skill_count = int((result or {}).get("skills_proposed", 0)) if isinstance(result, dict) else 0
                        conv_proc = int((result or {}).get("conversations_processed", 0)) if isinstance(result, dict) else 0
                        conv_tainted = int((result or {}).get("conversations_tainted", 0)) if isinstance(result, dict) else 0
                        state.complete_run(
                            principal.user_id,
                            memories_proposed=mem_count,
                            skills_proposed=skill_count,
                            conversations_processed=conv_proc,
                            conversations_tainted=conv_tainted,
                            trigger_source="manual",
                        )
                        return

                    assert latest_turn is not None
                    chat_app = getattr(services, "conversation_application", None)
                    chat_store = getattr(chat_app, "store", chat_app)
                    last_run_iso = state.status(principal.user_id).get("last_run")
                    batch_conversations: list[dict[str, Any]] = []
                    list_since = getattr(chat_store, "list_completed_conversations_since", None)
                    if callable(list_since):
                        try:
                            batch_conversations = list(list_since(principal.user_id, last_run_iso, limit=50))
                        except Exception:  # noqa: BLE001
                            batch_conversations = []
                    if not batch_conversations:
                        history = (
                            list(chat_store.history_for_turn(latest_turn))
                            if hasattr(chat_store, "history_for_turn")
                            else []
                        )
                        ledger = (
                            list(chat_store.tool_ledger(latest_turn, limit=200))
                            if hasattr(chat_store, "tool_ledger")
                            else []
                        )
                        conv_id = str(latest_turn.get("conversation_id") or "")
                        ext_taint = (
                            bool(chat_store.has_external_tool_calls(conv_id))
                            if conv_id and hasattr(chat_store, "has_external_tool_calls")
                            else False
                        )
                        batch_conversations = [{
                            "conversation_id": conv_id or None,
                            "project_id": latest_turn.get("project_id"),
                            "history": history,
                            "tool_ledger": ledger,
                            "had_untrusted_external_input": ext_taint,
                        }]
                    engine = getattr(chat_store, "_engine", None)
                    from agentos.agentic.transport_factory import build_provider_transport
                    from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
                    from agentos.providers.http_transport import HTTPProviderStreamTransport
                    from agentos.providers.keys import PostgresProviderApiKeyAdapter

                    mem_store = (
                        PostgresAgentMemoryStore(engine, user_id=principal.user_id)
                        if engine is not None
                        else None
                    )
                    provider_name = str(latest_turn.get("provider") or "")
                    model_id = str(latest_turn.get("model_id") or "")
                    provider = build_provider_transport(
                        engine,
                        user_id=principal.user_id,
                        provider=provider_name,
                        model_id=model_id,
                        cipher_required=True,
                        require_existing_key=False,
                        key_adapter_cls=PostgresProviderApiKeyAdapter,
                        http_transport_cls=HTTPProviderStreamTransport,
                    )
                    try:
                        consolidator = MemoryConsolidator(
                            provider,
                            provider_name=provider_name,
                            model_id=model_id,
                            memory_store=mem_store,
                            user_id=principal.user_id,
                            conversation_id=str(latest_turn.get("conversation_id") or "") or None,
                        )
                        batch_summary = consolidator.run_batch(principal.user_id, batch_conversations)
                        state.complete_run(
                            principal.user_id,
                            memories_proposed=int(batch_summary["memories_proposed"]),
                            skills_proposed=int(batch_summary["skills_proposed"]),
                            conversations_processed=int(batch_summary["conversations_processed"]),
                            conversations_tainted=int(batch_summary["conversations_tainted"]),
                            trigger_source="manual",
                        )
                    finally:
                        closer = getattr(provider, "close", None)
                        if callable(closer):
                            closer()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Manual memory consolidation failed for %s: %s", principal.user_id, exc)
                    state.release_run(principal.user_id, error=str(exc))

            try:
                thread = threading.Thread(
                    target=_worker,
                    name=f"autodream-{principal.user_id}",
                    daemon=True,
                )
                thread.start()
            except Exception as exc:  # noqa: BLE001
                state.release_run(principal.user_id, error=str(exc))
                raise

            return 202, {
                "accepted": True,
                "already_running": False,
                "conversation_id": str(latest_turn.get("conversation_id") or "") if latest_turn else None,
                "provider": str(latest_turn.get("provider") or "") if latest_turn else None,
                "model_id": str(latest_turn.get("model_id") or "") if latest_turn else None,
                **_format_status(services, state, principal.user_id),
            }

        status_code, payload = await run_in_threadpool(_sync)
        return JSONResponse(payload, status_code=status_code)


__all__ = ["register_memory_consolidation_routes"]
