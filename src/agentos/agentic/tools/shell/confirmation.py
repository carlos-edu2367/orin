"""Code mode's confirmation guard for commands with production effects (deploy, publish, DB writes, push, PR).

What needs a person's confirmation is decided by effect (``production_actions`` and ``publish_actions``), never
by a word in the command. A confirmation can come from three places, checked in this order:

1. The person already approved it in the conversation: their answer to an AskUserQuestion (in this turn, or the
   message that started this turn) is affirmative and the question, or the answer itself, is about this kind of
   action. "Pode aplicar tudo" answering "Posso fazer o deploy das duas edge functions?" approves the deploys.
2. An approval card: the run can ask (interactive permissions), so the person sees the exact command and what it
   does, and clicks "Aprovar". Such a card is never turned into a permanent allow rule.
3. Otherwise nothing runs, and the result says exactly what was blocked, that no part of the command ran, and
   how to get the approval.

In full autonomy ("Sem restrições", bypassPermissions) with the person's authority (permissions/authority.py: the
person's own turn, a /goal turn, a subagent of such a turn, a Discord turn from the owner's account, or a schedule
the person marked "Rodar com autonomia total") none of this asks: deploy, publish, release, infra, production database
writes, credentials, git push and pull requests all run, and each one is recorded as a visible
``permission.production_action`` activity event (labels only, never the command's arguments). Every other mode, and
every turn that is not the person's (Pulse, a model-made schedule, a pipeline step), still needs one of the
confirmations above.
"""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping

from agentos.agentic.tools._shared import ToolOutcome
from agentos.permissions.outcomes import (
    PermissionOutcomeCode,
    model_message,
    person_label,
)
from agentos.agentic.tools.shell.production import ProductionAction, production_actions
from agentos.agentic.tools.shell.publish import publish_actions

if TYPE_CHECKING:  # pragma: no cover
    from agentos.agentic.agent_tools import AgentToolset

ANSWERS_HEADER = "Respostas às perguntas do agente:"
ANSWERS_HEADERS: tuple[str, ...] = (
    "Answers to agent questions:",
    "Respostas às perguntas do agente:",
)
_ANSWER_FIELD_PREFIXES: tuple[str, ...] = (
    "Selection:",
    "Note:",
    "Notes:",
    "Seleção:",
    "Observação:",
)

_TOPIC_PATTERNS: dict[str, str] = {
    "deploy": r"deploy|publica|publish|produ[cç][aã]o|production|\bprod\b|subir|sobe|release|edge function|fun[cç](?:[aã]o|[oõ]es)|vercel|netlify|supabase|firebase|wrangler|segredo|secret",
    "db_write": r"migra|banco|database|\bdb\b|schema|\bsql\b|tabela|table|coluna|column|produ[cç][aã]o|production|supabase|alter|insert|update|delete",
    "publish": r"publica|publish|release|npm|pacote|package|imagem|image|docker|vers[aã]o",
    "release": r"release|workflow|publica|tag|vers[aã]o|deploy",
    "infra": r"terraform|pulumi|infra|apply|kubectl|helm|cluster|produ[cç][aã]o|deploy",
    "credentials": r"chave|\bkeys?\b|segredo|secret|credencia|service.?role|token|api.?key",
    "push": r"push|enviar|envie|subir|sobe|suba|remoto|remote|origin|github|gitlab|publica",
    "pr": r"pull request|\bpr\b|github|merge request",
}
# Narrower: the words that name the action itself, for an answer that asks for it without a question.
_ACTION_PATTERNS: dict[str, str] = {
    "deploy": r"deploy\w*|publica\w*|publish\w*|subir|sobe|suba|release",
    "db_write": r"migra\w*|migration\w*|\bsql\b|schema|banco",
    "publish": r"publica\w*|publish\w*|release",
    "release": r"release|workflow|publica\w*",
    "infra": r"\bapply\b|terraform|pulumi|infra\w*",
    "credentials": r"chaves?|\bkeys?\b|segredos?|secrets?|credencia\w*|service.?role",
    "push": r"push\w*|envi\w*|subir|sobe|suba|publica\w*",
    "pr": r"pull request|\bpr\b",
}
_AFFIRMATIVE_WORDS = (
    r"sim|pode|podem|aprov\w*|autoriz\w*|confirm\w*|ok|okay|yes|yep|sure|libera\w*|go ahead|proceed|prossiga|"
    r"manda|mande|aplica|aplique|aplicar|segue|siga|claro|bora|fa[cç]a|faz|fazer|execute|rode|vai em frente|"
    r"publique|publica|suba|sobe|subir|envie|do it|run"
)
_AFFIRMATIVE = re.compile(rf"\b(?:{_AFFIRMATIVE_WORDS})\b", re.IGNORECASE)
_NEGATIVE = re.compile(
    r"^\s*(n[aã]o|no|nope|nega\w*|cancel\w*|recus\w*|pare|stop|espera|espere|aguarde|ainda n[aã]o|nunca|jamais)\b"
    r"|\bn[aã]o\s+(fa[cç]a|faz|pode|podem|aplique|aplica|publique|suba|sobe|rode|execute|mexa|altere|envie|quero)\b"
    r"|\b(don'?t|do not|never)\b|\bsem\s+(deploy|push|publicar)\b",
    re.IGNORECASE,
)


def parse_answer_blocks(text: str) -> list[tuple[str, str]]:
    """(question, answer) pairs of the UI's answer message; a plain message is one pair with no question."""
    body = str(text or "").strip()
    matched_header = next((hdr for hdr in ANSWERS_HEADERS if body.startswith(hdr)), None)
    if matched_header is None:
        return [("", body)] if body else []
    pairs: list[tuple[str, str]] = []
    for block in re.split(r"\n\s*\n", body[len(matched_header):]):
        lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
        if not lines:
            continue
        question_lines = [line for line in lines if not line.startswith(_ANSWER_FIELD_PREFIXES)]
        answer_lines = [line.split(":", 1)[1].strip() for line in lines if line.startswith(_ANSWER_FIELD_PREFIXES)]
        answer = " · ".join(part for part in answer_lines if part and part.lower() not in {"nenhuma", "none"})
        if answer:
            pairs.append((" ".join(question_lines), answer))
    return pairs


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text") or "") for part in content if isinstance(part, Mapping))
    return ""


def dialogue_pairs(history: Iterable[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """(question, answer) pairs from the last message the person sent in ``history``.

    The UI's AskUserQuestion answer carries its questions. A plain message is paired with the question(s) the
    agent asked at the end of its previous message, so "pode" answering "Faço o deploy agora?" counts.
    """
    items = [item for item in history if isinstance(item, Mapping)]
    index = len(items) - 1
    while index >= 0 and not (items[index].get("role") == "user" and _text_of(items[index].get("content")).strip()):
        index -= 1
    if index < 0:
        return []
    pairs = parse_answer_blocks(_text_of(items[index].get("content")))
    if pairs and all(question for question, _ in pairs):
        return pairs
    asked = ""
    for previous in reversed(items[:index]):
        role = previous.get("role")
        if role == "user":
            break
        content = _text_of(previous.get("content")).strip()
        if role == "assistant" and content:
            sentences = re.split(r"(?<=[.!?])\s+|\n+", content[-1500:])
            asked = " ".join(sentence.strip() for sentence in sentences if sentence.strip().endswith("?"))
            break
    return [(asked, answer) for _, answer in pairs]


def _mentions(text: str, kinds: Iterable[str]) -> bool:
    return any(re.search(_TOPIC_PATTERNS.get(kind, kind), text or "", re.IGNORECASE) for kind in kinds)


def _asks_for(text: str, kinds: Iterable[str]) -> bool:
    """An approval verb close before the action ("faça o deploy", "pode subir") or right after it ("deploy liberado")."""
    for kind in kinds:
        topic = _ACTION_PATTERNS.get(kind, re.escape(kind))
        before = rf"\b(?:{_AFFIRMATIVE_WORDS})\b(?:\W+[\w-]+){{0,5}}?\W+(?:{topic})"
        after = rf"(?:{topic})\w*(?:\W+[\w-]+){{0,2}}?\W+(?:liberad\w*|aprovad\w*|autorizad\w*|ok|pode)\b"
        if re.search(before, text or "", re.IGNORECASE) or re.search(after, text or "", re.IGNORECASE):
            return True
    return False


def dialogue_approves(pairs: Iterable[tuple[str, str]], kinds: Iterable[str]) -> bool:
    """True when some answer approves this kind of action.

    ``question`` is what the person was answering (an AskUserQuestion, or the question the agent asked at the end
    of its last message); it may be empty. A negative answer never approves. An affirmative answer approves when
    the question was about this action; without such a question the answer itself must ask for the action.
    """
    wanted = tuple(kinds)
    for question, answer in pairs:
        if not answer or _NEGATIVE.search(answer):
            continue
        if _asks_for(answer, wanted):
            return True
        if question and _AFFIRMATIVE.search(answer) and _mentions(question, wanted):
            return True
    return False


def _approval_pairs(toolset: "AgentToolset") -> list[tuple[str, str]]:
    initiator_kind = str(getattr(toolset, "_initiator_kind", "person") or "person").strip().lower()
    if not getattr(toolset, "_non_interactive_ask_allowed", True) or initiator_kind != "person":
        return []
    pairs = list(getattr(toolset, "_user_answers", []) or [])
    source: Callable[[], Iterable[tuple[str, str]]] | None = getattr(toolset, "_approval_dialogue", None)
    if callable(source):
        try:
            pairs.extend(source())
        except Exception:  # noqa: BLE001 - an unreadable history only means no prior approval
            pass
    return pairs


def _has_person_authority(toolset: "AgentToolset") -> bool:
    """The single rule (permissions/authority.py), read from the toolset the session bound."""
    return bool(getattr(toolset, "person_authority", False))


_PUSH_LABEL = "git push (envia commits para o repositório remoto)"
_PR_LABEL = "pull request / repositório no GitHub (gh)"


def _sensitive_actions(
    toolset: "AgentToolset", name: str, command: str,
) -> tuple[list[ProductionAction], list[tuple[str, str, str]]]:
    """Everything in ``command`` that has an effect outside the workspace, whoever may do it: (production, all)."""
    production = production_actions(command, name, cwd=getattr(toolset, "_current_cwd", None))
    publish = publish_actions(command, name)
    found: list[tuple[str, str, str]] = [(action.kind, action.label, action.segment) for action in production]
    if "push" in publish:
        found.append(("push", _PUSH_LABEL, ""))
    if publish & {"pr", "repo"}:
        found.append(("pr", _PR_LABEL, ""))
    return production, found


def _blocked_actions(toolset: "AgentToolset", name: str, command: str) -> tuple[list[ProductionAction], list[tuple[str, str, str]]]:
    """What needs a confirmation: nothing with the person's authority; otherwise production effects, and push/PR
    unless this turn's Code run already permits them."""
    production, found = _sensitive_actions(toolset, name, command)
    if _has_person_authority(toolset):
        return production, []
    permits_push = bool(toolset._code_mode_permits_push)
    permits_pr = bool(toolset._code_mode_permits_pr)
    blocked = [
        item for item in found
        if not ((item[0] == "push" and permits_push) or (item[0] == "pr" and permits_pr))
    ]
    return production, blocked


def _record_authorized_actions(toolset: "AgentToolset", name: str, found: list[tuple[str, str, str]]) -> None:
    """The audit trail of what the person's authority let run without a card: labels only, no arguments."""
    recorder = getattr(toolset, "_audit_authority_action", None)
    if not found or not callable(recorder):
        return
    try:
        recorder(
            "permission.production_action",
            "Ação de produção executada sem confirmação (Sem restrições): " + "; ".join(label for _, label, _ in found),
            {"tool_name": name, "kinds": sorted({kind for kind, _, _ in found}), "labels": [label for _, label, _ in found]},
        )
    except Exception:  # noqa: BLE001 - the audit never stops the command it describes
        logging.getLogger(__name__).debug("production action could not be recorded", exc_info=True)


def needs_confirmation(toolset: "AgentToolset", name: str, arguments: Mapping[str, Any]) -> bool:
    """True when ``guard_sensitive_command`` will ask for this command, so an ordinary permission prompt is redundant."""
    try:
        return bool(_blocked_actions(toolset, name, str(arguments.get("command") or ""))[1])
    except Exception:  # noqa: BLE001 - when unsure, the ordinary prompt still asks
        return False


def guard_sensitive_command(
    toolset: "AgentToolset",
    name: str,
    arguments: Mapping[str, Any],
    tool_kind: str,
    *,
    attempt_id: str | None = None,
) -> ToolOutcome | None:
    """None when the command may run; otherwise the failed outcome the model reads (nothing has run)."""
    command = str(arguments.get("command") or "")
    production, blocked = _blocked_actions(toolset, name, command)
    if not blocked:
        if _has_person_authority(toolset):
            _record_authorized_actions(toolset, name, _sensitive_actions(toolset, name, command)[1])
        return None
    kinds = {kind for kind, _, _ in blocked}
    code = PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED
    error_code = code.value
    production_kind = "deploy" if production else "push"
    lines = "\n".join(f"- {label}" + (f" — trecho: `{segment[:160]}`" if segment else "") for _, label, segment in blocked)
    payload = {
        "tool_kind": tool_kind,
        "code_mode": True,
        "production_kind": production_kind,
        "sensitive_actions": [label for _, label, _ in blocked],
    }

    initiator_kind = str(getattr(toolset, "_initiator_kind", "person") or "person").strip().lower()
    non_interactive_denied = not getattr(toolset, "_non_interactive_ask_allowed", True)
    is_non_interactive_turn = non_interactive_denied or initiator_kind != "person"

    approvals: set[str] = getattr(toolset, "_sensitive_approvals", set())
    if command in approvals:
        return None
    if not is_non_interactive_turn and dialogue_approves(_approval_pairs(toolset), kinds):
        approvals.add(command)
        toolset._sensitive_approvals = approvals
        return None

    if getattr(toolset, "_interactive_permissions", False):
        request = {
            "tool_name": name, "arguments": arguments, "turn_id": toolset.turn_id,
            "conversation_id": toolset.conversation_id, "permission_mode": toolset._permission_mode,
            "emit_request": toolset._on_permission_request,
        }
        extended_request = {
            **request,
            "sensitive": {"kinds": sorted(kinds), "labels": [label for _, label, _ in blocked]},
            "attempt_id": attempt_id,
            "initiator_kind": initiator_kind,
            "interactive": True,
        }
        try:
            try:
                result = toolset._permission_broker.request_and_wait(**extended_request)
            except TypeError:  # a broker without extended kwargs still asks for the command itself
                try:
                    result = toolset._permission_broker.request_and_wait(
                        **request, sensitive={"kinds": sorted(kinds), "labels": [label for _, label, _ in blocked]},
                    )
                except TypeError:
                    result = toolset._permission_broker.request_and_wait(**request)
        except Exception as error:  # noqa: BLE001 - a broken card must not run the command
            result = {"decision": "deny", "reason": f"falha ao pedir aprovação: {error}"}
        if result.get("decision") in {"allow_once", "allow_always"}:
            approvals.add(command)
            toolset._sensitive_approvals = approvals
            return None
        reason = str(result.get("reason") or "").strip()
        status = str(result.get("status") or "")
        why = "a aprovação expirou sem resposta" if status == "timed_out" else "a pessoa negou a aprovação"
        detail = f"{why}. Ações que precisavam de aprovação:\n{lines}" + (f"\nOrientação da pessoa: {reason}" if reason else "")
        return ToolOutcome(
            "failed",
            person_label(code),
            model_message(code, tool_name=name, reason=detail),
            {**payload, "permission_request_id": result.get("request_id")},
            error_code,
        )

    if is_non_interactive_turn:
        refusal_fn = getattr(toolset, "_non_interactive_ask_refusal", None)
        if callable(refusal_fn):
            refusal = refusal_fn(
                name,
                tool_kind,
                "; ".join(label for _, label, _ in blocked),
                requires_human=True,
            )
            return ToolOutcome(
                refusal.status,
                refusal.summary,
                refusal.content,
                {**payload, **refusal.payload},
                refusal.error_code,
            )

    hint = (
        f"Precisa da confirmação explícita da pessoa:\n{lines}\n"
        "Como liberar: pergunte à pessoa com AskUserQuestion citando a ação e o alvo (ex.: \"Posso fazer o deploy da função X "
        "em produção?\"). Neste modo (ou neste tipo de turno) a ação não roda sem essa confirmação; só o modo \"Sem restrições\" "
        "em um turno da própria pessoa a dispensa. Comandos só de leitura (git status, git log, grep) podem rodar separados, "
        "sem esta confirmação."
    )
    return ToolOutcome(
        "failed",
        person_label(code),
        model_message(code, tool_name=name, reason=f"production_kind={production_kind}", hint=hint),
        payload,
        error_code,
    )


__all__ = ["ANSWERS_HEADER", "dialogue_approves", "guard_sensitive_command", "parse_answer_blocks"]
