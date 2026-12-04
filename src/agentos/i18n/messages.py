"""Backend translation catalog (canonical ``en`` + ``pt-BR``) for system errors and channel chrome."""

from __future__ import annotations

from typing import Any

from .language import normalize_ui_locale

CATALOG: dict[str, dict[str, str]] = {
    "en": {
        # /goal errors and evaluator messages
        "GOAL_OBJECTIVE_INVALID": "Objective must be between 1 and {max_chars} characters.",
        "GOAL_MAX_TOKENS_INVALID": "Token cap must be between {min_tokens} and {max_tokens}.",
        "GOAL_MAX_TOKENS_OUT_OF_RANGE": "Token cap is outside the allowed range.",
        "GOAL_ACTIVE": "There is already an active goal in this conversation. Use /goal clear to end it.",
        "GOAL_ALREADY_ACTIVE": "The goal for this conversation is already active.",
        "GOAL_NOT_FOUND": "There is no goal in this conversation.",
        "GOAL_NOT_RESUMABLE": "This goal has been closed and cannot be resumed. Use /goal to start a new one.",
        "EVALUATOR_INVALID_OUTPUT": "The goal evaluator returned an invalid response.",
        # /goal status & stop labels
        "goal.status.running": "Running",
        "goal.status.succeeded": "Completed",
        "goal.status.budget_exceeded": "Token budget reached",
        "goal.status.failed": "Stopped",
        "goal.status.interrupted": "Waiting for input",
        "goal.status.cancelled": "Cancelled",
        "goal.progress.summary": "Turn {turn} · {used_tokens}/{max_tokens} tokens",
        "goal.stop.done": "Objective achieved.",
        "goal.stop.budget": "Token budget reached.",
        "goal.stop.max_turns": "Maximum number of turns reached.",
        "goal.stop.no_progress": "Stopped after consecutive turns without measurable progress.",
        "goal.stop.evaluator_failed": "Stopped because the evaluator failed twice.",
        "goal.stop.cleared": "Goal cleared by user.",
        # Pipeline service/events chrome
        "pipeline.step.turn": "Turn",
        "pipeline.step.evaluate": "Evaluate",
        "pipeline.step.resume": "Resume",
        "pipeline.error.run_not_found": "Pipeline run not found.",
        "pipeline.error.cancelled": "Pipeline run cancelled.",
        # Discord status badges
        "discord.status.watching": "Running",
        "discord.status.running": "Running",
        "discord.status.starting": "Starting",
        "discord.status.queued": "Queued",
        "discord.status.waiting_user": "Waiting for your decision",
        "discord.status.completed": "Completed",
        "discord.status.succeeded": "Completed",
        "discord.status.failed": "Failed",
        "discord.status.error": "Failed",
        "discord.status.cancelled": "Cancelled",
        "discord.status.cancelling": "Cancelling",
        # Discord buttons
        "discord.button.approve": "Approve",
        "discord.button.allow_once": "Allow once",
        "discord.button.deny": "Deny",
        "discord.button.cancel": "Cancel",
        "discord.button.snooze": "Snooze",
        "discord.button.reject": "Dismiss",
        # Discord chrome & prompts
        "discord.answers_header": "Answers to agent questions:",
        "discord.session": "Session",
        "discord.session_footer": "Session: {conversation_id}",
        "discord.default": "Default",
        "discord.question": "Question",
        "discord.question_numbered": "Question {index}",
        "discord.option": "Option {index}",
        "discord.tool_permission": "Waiting for permission to run `{tool_name}`.",
        "discord.plan_review": "Waiting for your review of the proposed plan.",
        "discord.select_option": "Select an option...",
        "discord.select_options": "Select one or more options...",
        "discord.answered": "Answered",
        "discord.attachment_limit": "Only up to {limit} attachments can be processed per message.",
        "discord.attachment_budget": "Total attachments exceeded the {max_mb} MB message limit.",
        "discord.attachment_too_large": "Attachment `{filename}` exceeds the {max_mb} MB limit.",
        "discord.voice_inaudible": "Could not hear clear speech in that audio message.",
        "discord.voice_header": "Voice message transcript:",
        "discord.execution_failed": "Execution failed.",
        "discord.execution_done": "Execution completed.",
        "discord.could_not_complete": "Could not complete your request right now.",
        "discord.session_stopped": "Session stopped",
        "discord.slash.status_header": "**Orin Status**",
        "discord.slash.status_default_model": "- Default model: `{provider}/{model_id}`",
        "discord.slash.status_active_watches": "- Active watched sessions: **{count}**",
        "discord.slash.status_linked_conversation": "- Conversation linked to this channel: `{conversation_id}`",
        "discord.slash.status_friend_routing": "- Current routing: **Orin Friend** (DM)",
        "discord.slash.model_current": "Current configured model: `{provider}/{model_id}`.",
        "discord.slash.model_unavailable": "Model switching is not available for this conversation right now.",
        "discord.slash.model_change_failed": "Could not switch model to `{provider}/{model_id}` (not available).",
        "discord.slash.model_selected": "Model selected for this conversation: `{provider}/{model_id}`.",
        "discord.slash.code_prompt_required": "Provide a prompt to start the Code session (`/code prompt:...`).",
        "discord.slash.code_started": "Code session started (`{conversation_id}` · turn `{turn_id}`)\nModel: `{provider}/{model_id}`",
        "discord.slash.unknown_command": "Unknown command: `/{command_name}`.",
        # Pulse & quota friendly messages
        "pulse.quota_limited": "AI limit reached for now. Pulse will pause proactive checks until quota resets.",
        "pulse.daily_digest_title": "Daily Pulse Digest",
        "pulse.taint_approval_required": "This initiative uses external content and requires your approval before running.",
        "pulse.primary_delete_forbidden": "The primary Pulse cannot be deleted.",
        "pulse.cycle_skipped_budget": "Skipped proactive cycle: daily token budget reached.",
        "pulse.cycle_skipped_quiet_hours": "Skipped proactive cycle: currently inside quiet hours.",
        "pulse.cycle_skipped_no_delta": "Skipped proactive cycle: no new activity detected.",
    },
    "pt-BR": {
        # /goal errors and evaluator messages
        "GOAL_OBJECTIVE_INVALID": "O objetivo deve ter de 1 a {max_chars} caracteres.",
        "GOAL_MAX_TOKENS_INVALID": "O teto de tokens deve ficar entre {min_tokens} e {max_tokens}.",
        "GOAL_MAX_TOKENS_OUT_OF_RANGE": "O teto de tokens está fora da faixa permitida.",
        "GOAL_ACTIVE": "Já existe um objetivo ativo nesta conversa. Use /goal clear para encerrá-lo.",
        "GOAL_ALREADY_ACTIVE": "O objetivo desta conversa já está ativo.",
        "GOAL_NOT_FOUND": "Não há objetivo nesta conversa.",
        "GOAL_NOT_RESUMABLE": "Este objetivo foi encerrado e não pode ser retomado. Use /goal para criar outro.",
        "EVALUATOR_INVALID_OUTPUT": "O avaliador do objetivo retornou uma resposta inválida.",
        # /goal status & stop labels
        "goal.status.running": "Em execução",
        "goal.status.succeeded": "Concluído",
        "goal.status.budget_exceeded": "Teto de tokens atingido",
        "goal.status.failed": "Interrompido",
        "goal.status.interrupted": "Aguardando resposta",
        "goal.status.cancelled": "Cancelado",
        "goal.progress.summary": "Turno {turn} · {used_tokens}/{max_tokens} tokens",
        "goal.stop.done": "Objetivo concluído.",
        "goal.stop.budget": "Teto de tokens atingido.",
        "goal.stop.max_turns": "Número máximo de turnos atingido.",
        "goal.stop.no_progress": "Interrompido após turnos consecutivos sem progresso mensurável.",
        "goal.stop.evaluator_failed": "Interrompido porque o avaliador falhou duas vezes.",
        "goal.stop.cleared": "Objetivo encerrado pelo usuário.",
        # Pipeline service/events chrome
        "pipeline.step.turn": "Turno",
        "pipeline.step.evaluate": "Avaliar",
        "pipeline.step.resume": "Retomar",
        "pipeline.error.run_not_found": "Execução do pipeline não encontrada.",
        "pipeline.error.cancelled": "Execução do pipeline cancelada.",
        # Discord status badges
        "discord.status.watching": "Em execução",
        "discord.status.running": "Em execução",
        "discord.status.starting": "Iniciando",
        "discord.status.queued": "Na fila",
        "discord.status.waiting_user": "Aguardando sua decisão",
        "discord.status.completed": "Concluído",
        "discord.status.succeeded": "Concluído",
        "discord.status.failed": "Falhou",
        "discord.status.error": "Falhou",
        "discord.status.cancelled": "Cancelado",
        "discord.status.cancelling": "Cancelando",
        # Discord buttons
        "discord.button.approve": "Aprovar",
        "discord.button.allow_once": "Permitir 1x",
        "discord.button.deny": "Negar",
        "discord.button.cancel": "Cancelar",
        "discord.button.snooze": "Adiar",
        "discord.button.reject": "Dispensar",
        # Discord chrome & prompts
        "discord.answers_header": "Respostas às perguntas do agente:",
        "discord.session": "Sessão",
        "discord.session_footer": "Sessão: {conversation_id}",
        "discord.default": "Padrão",
        "discord.question": "Pergunta",
        "discord.question_numbered": "Pergunta {index}",
        "discord.option": "Opção {index}",
        "discord.tool_permission": "Aguardando permissão para executar `{tool_name}`.",
        "discord.plan_review": "Aguardando sua revisão do plano proposto.",
        "discord.select_option": "Selecione uma opção...",
        "discord.select_options": "Selecione uma ou mais opções...",
        "discord.answered": "Respondido",
        "discord.attachment_limit": "No máximo {limit} anexos podem ser processados por mensagem.",
        "discord.attachment_budget": "O tamanho total dos anexos excedeu o limite de {max_mb} MB por mensagem.",
        "discord.attachment_too_large": "O anexo `{filename}` excede o limite de {max_mb} MB.",
        "discord.voice_inaudible": "Não foi possível detectar fala clara nesse áudio.",
        "discord.voice_header": "Transcrição da mensagem de voz:",
        "discord.execution_failed": "A execução falhou.",
        "discord.execution_done": "Execução concluída.",
        "discord.could_not_complete": "Não foi possível concluir sua solicitação agora.",
        "discord.session_stopped": "Sessão interrompida",
        "discord.slash.status_header": "**Status do Orin**",
        "discord.slash.status_default_model": "- Modelo padrão: `{provider}/{model_id}`",
        "discord.slash.status_active_watches": "- Sessões acompanhadas ativas: **{count}**",
        "discord.slash.status_linked_conversation": "- Conversa vinculada a este canal: `{conversation_id}`",
        "discord.slash.status_friend_routing": "- Roteamento atual: conversa **Orin Friend** (DM)",
        "discord.slash.model_current": "Modelo atual configurado: `{provider}/{model_id}`.",
        "discord.slash.model_unavailable": "Troca de modelo não disponível para esta conversa no momento.",
        "discord.slash.model_change_failed": "Não foi possível alterar o modelo para `{provider}/{model_id}` (troca não disponível).",
        "discord.slash.model_selected": "Modelo selecionado para esta conversa: `{provider}/{model_id}`.",
        "discord.slash.code_prompt_required": "Informe um prompt para iniciar a sessão Code (`/code prompt:...`).",
        "discord.slash.code_started": "Sessão Code iniciada (`{conversation_id}` · turno `{turn_id}`)\nModelo: `{provider}/{model_id}`",
        "discord.slash.unknown_command": "Comando desconhecido: `/{command_name}`.",
        # Pulse & quota friendly messages
        "pulse.quota_limited": "Limite de IA atingido por enquanto. O Pulse vai pausar checagens proativas até a cota renovar.",
        "pulse.daily_digest_title": "Resumo Diário do Pulse",
        "pulse.taint_approval_required": "Esta iniciativa usa conteúdo externo e precisa da sua aprovação antes de executar.",
        "pulse.primary_delete_forbidden": "O Pulse principal não pode ser excluído.",
        "pulse.cycle_skipped_budget": "Ciclo proativo ignorado: orçamento diário de tokens atingido.",
        "pulse.cycle_skipped_quiet_hours": "Ciclo proativo ignorado: dentro do horário de silêncio.",
        "pulse.cycle_skipped_no_delta": "Ciclo proativo ignorado: nenhuma atividade nova detectada.",
    },
}


def translate(key: str, *, locale: str = "en", **params: Any) -> str:
    """Translate ``key`` into ``locale`` (``'en'`` or ``'pt-BR'``), formatting optional placeholders."""
    normalized = normalize_ui_locale(locale)
    template = CATALOG.get(normalized, CATALOG["en"]).get(key)
    if template is None:
        template = CATALOG["en"].get(key, key)
    if not params:
        return template
    try:
        return template.format(**params)
    except (KeyError, IndexError, ValueError):
        return template


__all__ = ["CATALOG", "translate"]
