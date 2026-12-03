"""Deterministic permission simulator, 30-day rule backtest and event explanation (R-65).

Never triggers side effects and never invokes an LLM classifier.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.engine import Engine

from agentos.persistence.postgres.tool_activity import PostgresToolActivitySink, get_activity_event
from agentos.permissions.engine import PermissionDecision, PermissionEngine
from agentos.permissions.outcomes import PermissionOutcomeCode, person_label
from agentos.permissions.rules import PermissionRule, parse_rule
from agentos.settings.loader import EffectiveSettings, SettingsLayer


def _clone_engine_deterministic(
    base_engine: PermissionEngine,
    candidate_rules: Mapping[str, Sequence[str]] | None = None,
) -> PermissionEngine:
    """Create a side-effect-free, classifier-free PermissionEngine with optional candidate rules."""
    layers = list(base_engine.settings.layers)
    if candidate_rules:
        perm_block: dict[str, list[str]] = {}
        for kind in ("allow", "ask", "deny"):
            raw_list = candidate_rules.get(kind)
            if raw_list:
                cleaned = [str(item).strip() for item in raw_list if isinstance(item, str) and str(item).strip()]
                if cleaned:
                    perm_block[kind] = cleaned
        if perm_block:
            layers.append(SettingsLayer(name="candidate", path=None, data={"permissions": perm_block}))

    merged_settings = EffectiveSettings(
        data=dict(base_engine.settings.data),
        provenance=dict(base_engine.settings.provenance),
        layers=tuple(layers),
        trusted=base_engine.settings.trusted,
        errors=base_engine.settings.errors,
        untrusted_ignored=base_engine.settings.untrusted_ignored,
    )
    cloned = PermissionEngine(
        base_engine.workspace_root,
        merged_settings,
        shell=base_engine.ctx.shell,
        home=base_engine.ctx.home,
        classifier=None,  # Deterministic simulation: never call an LLM classifier.
        additional_roots=base_engine.additional_roots,
    )
    # Also ensure candidate rules are explicitly parsed even if base_engine had custom internal lists.
    if candidate_rules and not layers[-1].data.get("permissions"):
        return cloned
    return cloned


def _label_for_decision(decision: PermissionDecision) -> str:
    if decision.behavior == "allow":
        if decision.taint_audit_note:
            return "Permitido (turno com conteúdo externo auditado)"
        return "Permitido"
    if decision.behavior == "ask":
        if decision.taint_hardened:
            return "Confirmação necessária (turno com conteúdo externo)"
        if decision.layer == "destructive_hint":
            return "Confirmação necessária para ação destrutiva"
        return person_label(PermissionOutcomeCode.PERMISSION_ALREADY_WAITING)
    if decision.layer == "plan":
        return person_label(PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY)
    if decision.layer == "dont_ask" or "dontask" in (decision.reason or "").lower():
        return person_label(PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE)
    return person_label(PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE)


def _label_for_recorded(decision: str | None, layer: str | None, error_code: str | None) -> str:
    if error_code:
        try:
            return person_label(PermissionOutcomeCode(error_code))
        except ValueError:
            pass
    norm_dec = (decision or "").strip().lower()
    norm_layer = (layer or "").strip().lower()
    if norm_dec in {"allow", "allow_once", "allow_always", "allow_conversation"}:
        return "Permitido"
    if norm_dec == "ask":
        if "taint" in norm_layer:
            return "Confirmação necessária (turno com conteúdo externo)"
        if norm_layer == "destructive_hint":
            return "Confirmação necessária para ação destrutiva"
        return person_label(PermissionOutcomeCode.PERMISSION_ALREADY_WAITING)
    if norm_dec == "deny":
        if norm_layer == "plan":
            return person_label(PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY)
        if norm_layer == "dont_ask":
            return person_label(PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE)
        return person_label(PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE)
    return "Decisão registrada"


def simulate_what_if(
    engine: PermissionEngine,
    *,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
    mode: str = "ask_permissions",
    initiator_kind: str = "person",
    turn_tainted: bool = False,
    taint_policy: str = "audit",
    candidate_rules: Mapping[str, Sequence[str]] | None = None,
    policy_tags: Sequence[str] = (),
    plan_mode_active: bool = False,
) -> dict[str, Any]:
    """Run ``PermissionEngine.decide`` deterministically with no side effects and no LLM."""
    eval_engine = _clone_engine_deterministic(engine, candidate_rules=candidate_rules)
    decision = eval_engine.decide(
        tool_name,
        dict(arguments or {}),
        mode,
        plan_mode_active=plan_mode_active,
        initiator_kind=initiator_kind,
        turn_tainted=turn_tainted,
        taint_policy=taint_policy,
        policy_tags=tuple(policy_tags),
    )
    return {
        "tool_name": tool_name,
        "behavior": decision.behavior,
        "layer": decision.layer,
        "matched_rule": decision.rule,
        "rule_source": decision.source,
        "reason": decision.reason,
        "requires_human": decision.requires_human,
        "taint_hardened": decision.taint_hardened,
        "taint_audit_note": decision.taint_audit_note,
        "person_label": _label_for_decision(decision),
    }


def _normalize_behavior(raw: str | None) -> str | None:
    text = (raw or "").strip().lower()
    if text in {"allow", "allow_once", "allow_always", "allow_conversation"}:
        return "allow"
    if text == "ask":
        return "ask"
    if text == "deny":
        return "deny"
    return None


def validate_candidate_rules(candidate_rules: Mapping[str, Sequence[str]] | None) -> list[str]:
    """Return syntax problems for any candidate rule that fails ``parse_rule``."""
    problems: list[str] = []
    if not candidate_rules:
        return problems
    for kind in ("allow", "ask", "deny"):
        for raw in candidate_rules.get(kind) or ():
            text = str(raw).strip()
            if not text:
                continue
            parsed: PermissionRule | None = parse_rule(text, kind=kind, source="candidate")
            if parsed is None:
                problems.append(f"Regra inválida ({kind}): '{text[:200]}'")
    return problems


def run_rule_backtest(
    base_engine: PermissionEngine,
    candidate_rules: Mapping[str, Sequence[str]] | None,
    attempts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Re-evaluate historical attempts against ``candidate_rules`` without LLM calls."""
    baseline_engine = _clone_engine_deterministic(base_engine, candidate_rules=None)
    candidate_engine = _clone_engine_deterministic(base_engine, candidate_rules=candidate_rules)

    newly_allowed = 0
    newly_asked = 0
    newly_denied = 0
    unchanged = 0
    changes: list[dict[str, Any]] = []

    for attempt in attempts:
        tool_name = str(attempt.get("tool_name") or "").strip()
        if not tool_name:
            continue
        raw_args = attempt.get("arguments")
        arguments = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        mode = str(attempt.get("permission_mode") or "ask_permissions")
        initiator_kind = str(attempt.get("initiator_kind") or "person")

        before = _normalize_behavior(attempt.get("decision"))
        if before is None:
            before = baseline_engine.decide(
                tool_name,
                arguments,
                mode,
                initiator_kind=initiator_kind,
            ).behavior

        after_decision = candidate_engine.decide(
            tool_name,
            arguments,
            mode,
            initiator_kind=initiator_kind,
        )
        after = after_decision.behavior

        if after == before:
            unchanged += 1
            continue

        if after == "allow":
            newly_allowed += 1
        elif after == "ask":
            newly_asked += 1
        else:
            newly_denied += 1

        if len(changes) < 50:
            changes.append({
                "event_id": attempt.get("event_id"),
                "attempt_id": attempt.get("attempt_id"),
                "conversation_id": attempt.get("conversation_id"),
                "created_at": attempt.get("created_at"),
                "tool_name": tool_name,
                "initiator_kind": initiator_kind,
                "before": before,
                "after": after,
                "layer": after_decision.layer,
                "matched_rule": after_decision.rule,
                "rule_source": after_decision.source,
                "reason": after_decision.reason,
                "person_label": _label_for_decision(after_decision),
            })

    return {
        "total_evaluated": newly_allowed + newly_asked + newly_denied + unchanged,
        "newly_allowed": newly_allowed,
        "newly_asked": newly_asked,
        "newly_denied": newly_denied,
        "unchanged": unchanged,
        "changes": changes,
    }


def explain_activity_event(
    store: PostgresToolActivitySink | Engine,
    user_id: str,
    event_id: str,
) -> dict[str, Any] | None:
    """Explain why a recorded tool activity event was decided as it was (scoped by ``user_id``)."""
    engine = store.engine if isinstance(store, PostgresToolActivitySink) else store
    item = get_activity_event(engine, user_id, event_id)
    if item is None:
        return None
    payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
    return {
        "event_id": item["event_id"],
        "attempt_id": item["attempt_id"],
        "conversation_id": item["conversation_id"],
        "turn_id": item["turn_id"],
        "tool_name": item["tool_name"],
        "decision": item["decision"],
        "outcome": item["outcome"],
        "layer": item["layer"] or payload.get("layer") or "",
        "matched_rule": item["rule"],
        "rule_source": payload.get("rule_source") or payload.get("source"),
        "reason": item["reason"],
        "initiator_kind": item["initiator_kind"],
        "channel": item["channel"],
        "person_label": _label_for_recorded(item["decision"], item["layer"], item.get("error_code")),
        "created_at": item["created_at"],
    }


__all__ = [
    "explain_activity_event",
    "run_rule_backtest",
    "simulate_what_if",
    "validate_candidate_rules",
]
