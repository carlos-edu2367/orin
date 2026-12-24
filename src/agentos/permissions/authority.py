"""Who may use full autonomy ("Sem restrições") without a confirmation: the single definition (fase 2, etapa 1).

In ``full_autonomy`` nothing asks for a confirmation *when the authority comes from the person*: deploy, production
databases, credentials, publish, release, infra, push, PR, destructive MCP tools, ``forget_memory``, plugins, skills,
a preview in a new folder and session proposals. What is decided here is only whether the authority is the person's;
every other safeguard stays where it was: explicit ``deny``/``ask`` rules, ``permissions.disableBypassPermissionsMode``,
the hard block on commands that take the machine down, the folder confinement of a shared server, secrets never
printed, and taint ``enforce`` in Pulse turns.

The authority is the person's when the effective mode is ``full_autonomy`` and one of these holds:

* the turn's initiator is the person (this includes the turns of ``/goal``, which run as the person, and Discord
  messages: the bridge drops every author that is not in the profile's ``allowed_discord_user_ids``, so a Discord turn
  that reaches a conversation comes from the account that owns it and is created with initiator ``person``);
* the toolset belongs to a subagent of a turn that had this authority (``inherited``, an explicit flag passed from the
  parent, never inferred from the mode alone);
* the turn was started by a schedule that the person created with the explicit "Rodar com autonomia total" option
  (``schedule_full_autonomy``, stored in ``schedules.policies`` and accepted by the API only for the person's own
  schedules, never for ``source="cron"``/``wakeup``/``monitor``/``subagent``).

A Pulse suggestion the person approved counts as their own turn only when they set a session mode for that Pulse and the
suggestion was not written from outside content (``pulse/session_mode.py``).

Never the person's authority: what the Pulse starts by itself, a schedule without that option (including every ``CronCreate`` job), pipeline
steps, an unknown initiator and a subagent whose parent had no authority.
"""
from __future__ import annotations

from agentos.code_mode.models import CodePermissionMode, normalize_permission_mode

PERSON_INITIATOR = "person"
SCHEDULE_INITIATOR = "schedule"
# Schedule sources a person creates in the UI; every other source (cron, wakeup, monitor, subagent) is the model's.
PERSON_SCHEDULE_SOURCES: frozenset[str] = frozenset({"user"})


def _is_full_autonomy(mode: object) -> bool:
    if mode is None or not str(getattr(mode, "value", mode) or "").strip():
        return False
    try:
        return normalize_permission_mode(mode) is CodePermissionMode.FULL_AUTONOMY  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - an unreadable mode is never full autonomy
        return False


def has_person_authority(
    mode: object,
    initiator_kind: object = PERSON_INITIATOR,
    *,
    inherited: bool = False,
    schedule_full_autonomy: bool = False,
) -> bool:
    """True when ``mode`` is full autonomy and the authority behind the turn is the person's (see the module doc)."""
    if not _is_full_autonomy(mode):
        return False
    if inherited:
        return True
    initiator = str(initiator_kind or "").strip().lower()
    if initiator == PERSON_INITIATOR:
        return True
    return initiator == SCHEDULE_INITIATOR and bool(schedule_full_autonomy)


def schedule_grants_full_autonomy(rule: object, policies: object) -> bool:
    """True when a schedule row carries the person's "Rodar com autonomia total": a ``user`` source plus the policy flag."""
    if not isinstance(rule, dict) or not isinstance(policies, dict):
        return False
    source = str(rule.get("source") or "user").strip().lower()
    return source in PERSON_SCHEDULE_SOURCES and policies.get("full_autonomy") is True


__all__ = ["has_person_authority", "schedule_grants_full_autonomy", "PERSON_SCHEDULE_SOURCES"]
