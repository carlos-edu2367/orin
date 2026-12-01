"""Closed vocabulary of permission decision outcomes for models and people (R-64)."""
from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class PermissionOutcomeCode(StrEnum):
    PERMISSION_DECLINED_BY_PERSON = "PERMISSION_DECLINED_BY_PERSON"
    PERMISSION_DENIED_BY_RULE = "PERMISSION_DENIED_BY_RULE"
    PERMISSION_DENIED_BY_HOOK = "PERMISSION_DENIED_BY_HOOK"
    PERMISSION_DENIED_NON_INTERACTIVE = "PERMISSION_DENIED_NON_INTERACTIVE"
    PERMISSION_ALREADY_WAITING = "PERMISSION_ALREADY_WAITING"
    PERMISSION_WITHDRAWN_RULE_ALLOWS = "PERMISSION_WITHDRAWN_RULE_ALLOWS"
    PERMISSION_OUTCOME_UNKNOWN = "PERMISSION_OUTCOME_UNKNOWN"
    PERMISSION_NOT_RUN_AFTER_FAILURE = "PERMISSION_NOT_RUN_AFTER_FAILURE"
    PERMISSION_PLAN_MODE_READONLY = "PERMISSION_PLAN_MODE_READONLY"
    PERMISSION_PLAN_APPROVAL_REQUIRED = "PERMISSION_PLAN_APPROVAL_REQUIRED"
    PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED = "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED"


DO_NOT_RETRY_INSTRUCTION = (
    "Do not retry this tool call with the same arguments or attempt to bypass this refusal. "
    "Respect the decision, explain briefly what was blocked, and adjust your approach or ask the person how to proceed."
)

FOR_PERSON: Mapping[PermissionOutcomeCode, str] = {
    PermissionOutcomeCode.PERMISSION_DECLINED_BY_PERSON: "Permissão negada pelo usuário",
    PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE: "Permissão negada por regra",
    PermissionOutcomeCode.PERMISSION_DENIED_BY_HOOK: "Permissão negada por hook",
    PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE: "Confirmação necessária em modo não interativo",
    PermissionOutcomeCode.PERMISSION_ALREADY_WAITING: "Aguardando decisão de permissão",
    PermissionOutcomeCode.PERMISSION_WITHDRAWN_RULE_ALLOWS: "Pedido retirado (regra já autoriza)",
    PermissionOutcomeCode.PERMISSION_OUTCOME_UNKNOWN: "Resultado de permissão indefinido",
    PermissionOutcomeCode.PERMISSION_NOT_RUN_AFTER_FAILURE: "Não executado após falha anterior",
    PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY: "Bloqueado no Modo Plano",
    PermissionOutcomeCode.PERMISSION_PLAN_APPROVAL_REQUIRED: "Aguardando aprovação do plano",
    PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED: "Confirmação necessária para produção/publicação",
}

_MODEL_TEMPLATES: Mapping[PermissionOutcomeCode, str] = {
    PermissionOutcomeCode.PERMISSION_DECLINED_BY_PERSON: "The person declined permission to run `{tool_name}`.",
    PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE: "Execution of `{tool_name}` was denied by permission rules.",
    PermissionOutcomeCode.PERMISSION_DENIED_BY_HOOK: "Execution of `{tool_name}` was denied by a permission hook.",
    PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE: (
        "`{tool_name}` requires human confirmation, and this run cannot prompt interactively."
    ),
    PermissionOutcomeCode.PERMISSION_ALREADY_WAITING: (
        "`{tool_name}` is already waiting for a pending permission decision."
    ),
    PermissionOutcomeCode.PERMISSION_WITHDRAWN_RULE_ALLOWS: (
        "The pending permission prompt for `{tool_name}` was withdrawn because an active rule allows it."
    ),
    PermissionOutcomeCode.PERMISSION_OUTCOME_UNKNOWN: (
        "Permission for `{tool_name}` could not be confirmed; the tool was not executed."
    ),
    PermissionOutcomeCode.PERMISSION_NOT_RUN_AFTER_FAILURE: (
        "`{tool_name}` was not executed because an earlier required step failed."
    ),
    PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY: (
        "In Plan Mode, only read-only tools and edits to plan files under `.orin/plans/` are allowed; "
        "`{tool_name}` was blocked."
    ),
    PermissionOutcomeCode.PERMISSION_PLAN_APPROVAL_REQUIRED: (
        "In Code Mode, register the contract and wait for plan approval before running `{tool_name}`."
    ),
    PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED: (
        "Nada foi executado: `{tool_name}` requires explicit human confirmation for a production or publish action."
    ),
}

_NON_REFUSAL_CODES: frozenset[PermissionOutcomeCode] = frozenset({
    PermissionOutcomeCode.PERMISSION_WITHDRAWN_RULE_ALLOWS,
})

ALL_PERMISSION_OUTCOME_CODES: frozenset[str] = frozenset(code.value for code in PermissionOutcomeCode)
PERMISSION_REFUSAL_OUTCOME_CODES: frozenset[str] = frozenset(
    code.value for code in PermissionOutcomeCode if code not in _NON_REFUSAL_CODES
)


def _coerce_code(code: PermissionOutcomeCode | str) -> PermissionOutcomeCode:
    if isinstance(code, PermissionOutcomeCode):
        return code
    try:
        return PermissionOutcomeCode(str(code))
    except ValueError:
        return PermissionOutcomeCode.PERMISSION_OUTCOME_UNKNOWN


def person_label(code: PermissionOutcomeCode | str) -> str:
    """Short human-facing label for UI cards and activity summaries (never leaks model directives)."""
    resolved = _coerce_code(code)
    return FOR_PERSON.get(resolved, "Permissão negada")


def model_message(
    code: PermissionOutcomeCode | str,
    *,
    tool_name: str,
    reason: str | None = None,
    hint: str | None = None,
) -> str:
    """Model-facing refusal message; appends DO_NOT_RETRY_INSTRUCTION on every refusal."""
    resolved = _coerce_code(code)
    template = _MODEL_TEMPLATES.get(
        resolved,
        "Permission for `{tool_name}` was refused; the tool was not executed.",
    )
    parts = [template.format(tool_name=str(tool_name or "tool"))]
    clean_reason = str(reason or "").strip()
    if clean_reason:
        parts.append(f"Reason: {clean_reason}")
    clean_hint = str(hint or "").strip()
    if clean_hint:
        parts.append(clean_hint)
    if resolved not in _NON_REFUSAL_CODES:
        parts.append(DO_NOT_RETRY_INSTRUCTION)
    return "\n".join(parts)


__all__ = [
    "ALL_PERMISSION_OUTCOME_CODES",
    "DO_NOT_RETRY_INSTRUCTION",
    "FOR_PERSON",
    "PERMISSION_REFUSAL_OUTCOME_CODES",
    "PermissionOutcomeCode",
    "model_message",
    "person_label",
]
