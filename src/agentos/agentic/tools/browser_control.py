"""Human browser handoff and blind secret request tools (R-42 / Etapa 3.13)."""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from pydantic import Field

from agentos.agentic.tools._shared import _schema
from agentos.agentic.tools.spec import ToolInput, ToolSpec
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.browser.secret_filler import SECRET_FIELD_BY_REF


class BrowserRequestHelpArgs(ToolInput):
    reason: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Por que o navegador precisa de ajuda humana (ex.: CAPTCHA, 2FA, login manual).",
    )


class BrowserRequestSecretArgs(ToolInput):
    field_label: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Rótulo legível do campo sensível exibido para a pessoa (ex.: 'Senha', 'Código 2FA').",
    )
    ref: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Referência (ref) do campo extraída do browser_snapshot mais recente.",
    )
    snapshot_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Identificador snapshot_id devolvido pelo browser_snapshot mais recente.",
    )
    reason: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Motivo pelo qual a credencial ou segredo é necessário neste passo.",
    )


def await_browser_handoff_if_needed(
    outcome: Any,
    *,
    handoff_store: PostgresBrowserHandoffStore | None = None,
    engine: Any | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    poll_interval: float = 0.25,
    timeout: float = 600.0,
) -> Any:
    """Cooperatively wait when a tool returns ``waiting_human_handoff=True`` (used by runtime.py and native_turn.py)."""
    from agentos.agentic.agent_tools import ToolOutcome

    if not isinstance(outcome, ToolOutcome):
        return outcome
    payload = outcome.payload if isinstance(outcome.payload, Mapping) else {}
    if not payload.get("waiting_human_handoff"):
        return outcome
    request_id = str(payload.get("handoff_request_id") or "").strip()
    if not request_id:
        return outcome
    store = handoff_store
    if store is None and engine is not None:
        store = PostgresBrowserHandoffStore(engine)
    if store is None:
        return outcome

    try:
        resolved = store.wait_for_resolution(
            request_id,
            poll_interval=poll_interval,
            timeout=timeout,
            is_cancelled=is_cancelled,
            on_heartbeat=on_heartbeat,
        )
    except TypeError:
        resolved = store.wait_for_resolution(
            request_id,
            poll_interval=poll_interval,
            timeout=timeout,
            is_cancelled=is_cancelled,
        )
    status = str((resolved or {}).get("status") or "cancelled")
    kind = str((resolved or {}).get("kind") or payload.get("handoff_kind") or "help")
    # Never include any secret value; only structured non-sensitive resolution metadata.
    result_data: dict[str, Any] = {
        "handoff_request_id": request_id,
        "kind": kind,
        "status": status,
        "resolved": status in {"released", "secret_submitted"},
    }
    if resolved and resolved.get("secret_ending"):
        result_data["secret_ending"] = resolved["secret_ending"]
    new_payload = {
        **dict(payload),
        "waiting_human_handoff": False,
        "handoff_status": status,
        "tool_output": result_data,
    }
    if status == "secret_submitted":
        return ToolOutcome(
            "succeeded",
            "Segredo preenchido no campo do navegador pela pessoa",
            json.dumps(result_data, ensure_ascii=False),
            new_payload,
        )
    if status == "released":
        return ToolOutcome(
            "succeeded",
            "Pessoa devolveu o controle do navegador",
            json.dumps(result_data, ensure_ascii=False),
            new_payload,
        )
    return ToolOutcome(
        "failed",
        f"Handoff do navegador encerrado ({status})",
        json.dumps(result_data, ensure_ascii=False),
        new_payload,
        "BROWSER_HANDOFF_CANCELLED" if status == "cancelled" else "BROWSER_HANDOFF_EXPIRED",
    )


class BrowserControlTools:
    """Mixin on ``AgentToolset`` exposing ``browser_request_help`` and ``browser_request_secret``."""

    def _browser_handoff_context(self) -> tuple[PostgresBrowserHandoffStore | None, str, str, str]:
        store = getattr(self, "_browser_handoff_store", None)
        if store is None:
            chat_store = getattr(self, "_chat_store", None)
            engine = getattr(chat_store, "engine", None) or getattr(chat_store, "_engine", None)
            if engine is not None:
                store = PostgresBrowserHandoffStore(engine)
        ctx = getattr(self, "_lifecycle_context", None) or {}
        conv_id = str(
            getattr(self, "conversation_id", None)
            or getattr(self, "_conversation_id", None)
            or getattr(self, "_browser_conversation_id", None)
            or ctx.get("conversation_id")
            or getattr(getattr(self, "workspace", None), "conversation_id", "")
            or ""
        ).strip()
        turn_id = str(
            getattr(self, "turn_id", None)
            or ctx.get("turn_id")
            or ""
        ).strip()
        user_id = str(
            getattr(self, "_user_id", None)
            or getattr(self, "_project_user_id", None)
            or getattr(self, "_skill_user_id", None)
            or ctx.get("user_id")
            or "local"
        ).strip()
        return store, conv_id, turn_id, user_id

    def _browser_request_help(self, reason: str) -> Any:
        from agentos.agentic.agent_tools import ToolOutcome

        clean_reason = str(reason or "").strip()
        if not clean_reason:
            return ToolOutcome("failed", "Motivo obrigatório", "Informe o motivo do pedido de ajuda no navegador.", {}, "INVALID_ARGUMENTS")
        store, conv_id, turn_id, user_id = self._browser_handoff_context()
        if store is None or not conv_id:
            return ToolOutcome(
                "failed",
                "Handoff de navegador indisponível",
                "Não foi possível iniciar o pedido de ajuda humana no navegador sem contexto de conversa ativo.",
                {},
                "BROWSER_HANDOFF_UNAVAILABLE",
            )
        row = store.create_request(
            conversation_id=conv_id,
            turn_id=turn_id,
            user_id=user_id,
            kind="help",
            source="model",
            reason=clean_reason,
        )
        request_id = str(row["request_id"])
        data = {
            "handoff_request_id": request_id,
            "kind": "help",
            "status": "pending",
            "reason": clean_reason,
        }
        return ToolOutcome(
            "succeeded",
            "Aguardando ajuda humana no navegador",
            json.dumps(data, ensure_ascii=False),
            {
                "waiting_human_handoff": True,
                "handoff_request_id": request_id,
                "handoff_kind": "help",
                "reason": clean_reason,
                "browser_handoff": data,
                "tool_output": data,
            },
        )

    def _browser_request_secret(self, field_label: str, ref: str, snapshot_id: str, reason: str) -> Any:
        from agentos.agentic.agent_tools import ToolOutcome

        label = str(field_label or "").strip()
        clean_ref = str(ref or "").strip()
        clean_snap = str(snapshot_id or "").strip()
        clean_reason = str(reason or "").strip()
        if not (label and clean_ref and clean_snap and clean_reason):
            return ToolOutcome(
                "failed",
                "Parâmetros obrigatórios ausentes",
                "Informe field_label, ref, snapshot_id e reason.",
                {},
                "INVALID_ARGUMENTS",
            )
        store, conv_id, turn_id, user_id = self._browser_handoff_context()
        if store is None or not conv_id:
            return ToolOutcome(
                "failed",
                "Handoff de navegador indisponível",
                "Não foi possível solicitar preenchimento seguro sem contexto de conversa ativo.",
                {},
                "BROWSER_HANDOFF_UNAVAILABLE",
            )
        row = store.create_request(
            conversation_id=conv_id,
            turn_id=turn_id,
            user_id=user_id,
            kind="secret",
            source="model",
            reason=clean_reason,
            field_label=label,
            field_ref=clean_ref,
            snapshot_id=clean_snap,
        )
        request_id = str(row["request_id"])
        data = {
            "handoff_request_id": request_id,
            "kind": "secret",
            "status": "pending",
            "field_label": label,
            "field_ref": clean_ref,
            "snapshot_id": clean_snap,
            "reason": clean_reason,
        }
        return ToolOutcome(
            "succeeded",
            f"Aguardando preenchimento seguro de '{label}'",
            json.dumps(data, ensure_ascii=False),
            {
                "waiting_human_handoff": True,
                "handoff_request_id": request_id,
                "handoff_kind": "secret",
                "field_label": label,
                "field_ref": clean_ref,
                "snapshot_id": clean_snap,
                "reason": clean_reason,
                "browser_handoff": data,
                "tool_output": data,
            },
        )


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="browser_request_help",
        description=(
            "Pede que a pessoa assuma temporariamente o navegador na Bancada (por exemplo para resolver "
            "CAPTCHA, 2FA ou login manual) e pausa o turno até ela devolver o controle ou cancelar."
        ),
        legacy_schema=_schema(
            {
                "reason": {
                    "type": "string",
                    "description": "Por que a ação humana no navegador é necessária.",
                },
            },
            ("reason",),
        ),
        handler="_browser_request_help",
        kind="interaction",
        read_only=False,
        policy_tags=("interaction", "browser"),
        available=lambda ts: getattr(ts, "_browser_handoff_store", None) is not None,
        input_model=BrowserRequestHelpArgs,
        order=755,
    ),
    ToolSpec(
        key="browser_request_secret",
        description=(
            "Solicita que a pessoa informe um segredo (senha, token, código 2FA) para preenchimento cego "
            "diretamente no navegador sem expor o valor ao modelo nem aos logs. "
            f"{SECRET_FIELD_BY_REF}"
        ),
        legacy_schema=_schema(
            {
                "field_label": {
                    "type": "string",
                    "description": "Rótulo legível do campo para a pessoa (ex.: 'Senha').",
                },
                "ref": {
                    "type": "string",
                    "description": "Referência (ref) do campo no browser_snapshot mais recente.",
                },
                "snapshot_id": {
                    "type": "string",
                    "description": "snapshot_id do browser_snapshot mais recente.",
                },
                "reason": {
                    "type": "string",
                    "description": "Motivo pelo qual o segredo é necessário neste campo.",
                },
            },
            ("field_label", "ref", "snapshot_id", "reason"),
        ),
        handler="_browser_request_secret",
        kind="interaction",
        read_only=False,
        policy_tags=("interaction", "browser", "secret"),
        available=lambda ts: getattr(ts, "_browser_handoff_store", None) is not None,
        input_model=BrowserRequestSecretArgs,
        order=756,
    ),
)

__all__ = [
    "BrowserControlTools",
    "BrowserRequestHelpArgs",
    "BrowserRequestSecretArgs",
    "SPECS",
    "await_browser_handoff_if_needed",
]
