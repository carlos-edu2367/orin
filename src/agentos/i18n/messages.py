"""Backend translation catalog (canonical ``en`` + ``pt-BR``) for system errors and channel chrome."""

from __future__ import annotations

from typing import Any

from .language import normalize_ui_locale

CATALOG: dict[str, dict[str, str]] = {
    "en": {
        # /goal errors and evaluator messages
        "GOAL_OBJECTIVE_INVALID": "Objective must be between 1 and {max_chars} characters.",
        "GOAL_MAX_TOKENS_INVALID": "Token cap must be at least {min_tokens}.",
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
        "goal.notify.done": "Goal achieved: {objective}",
        "goal.notify.blocked": "Goal blocked, it needs you: {objective}",
        "goal.notify.recovered": "The goal had no running turn (Orin restarted or a turn was lost); it was picked up again. {objective}",
        "goal.notify.retry_exhausted": "Goal stopped after {attempts} failed turns in a row. Use Continue to try again: {objective}",
        "goal.notify.unrecoverable": "Goal stopped, retrying will not help ({code}). Fix it and continue: {objective}",
        "goal.notify.quota_wait": "Usage limit reached: the goal resumes on its own at {at}. {objective}",
        "goal.notify.budget": "Goal paused: the token budget was reached. {objective}",
        "goal.notify.idle_nudge": "The goal agent did nothing for {minutes} min; I nudged it to get back to work. {objective}",
        "goal.notify.idle_stuck": "The goal agent is still idle after {nudges} nudges ({minutes} min without action). Take a look: {objective}",
        "goal.stop.turn_failed": "A turn failed and the goal was parked.",
        "goal.stop.turn_cancelled": "Stopped by you; resume to continue.",
        "goal.stop.waiting_user": "Waiting for your answer.",
        "goal.stop.reconciliation": "A turn needs a decision about its side effects.",
        "goal.stop.retry_exhausted": "Stopped after too many failed turns in a row.",
        "goal.stop.unrecoverable": "Stopped by an error that retrying cannot fix.",
        "goal.stop.blocked": "The agent declared a blocker that needs you.",
        "goal.stop.send_failed": "Could not start the next turn.",
        "goal.retry.backoff": "Temporary failure ({code}); trying again at {at}.",
        "goal.retry.quota": "Usage limit; trying again at {at}.",
        "goal.idle.nudged": "No action for {minutes} min; the agent was nudged.",
        "goal.continuation.chip": "Goal: continuation {index}",
        "goal.directive.start": (
            "[Goal mode] The person started a goal for this conversation. Work until it is fully achieved, in as many turns as it "
            "takes; there is no turn or time limit.\n\n"
            "Objective (keep it intact; never redefine success around a smaller task):\n{objective}\n\n"
            "How to work:\n"
            "- Do not stop to ask questions or for confirmation. Choose the most reasonable path, say briefly what you decided and "
            "keep going. If only the person can provide something, finish everything else first and explain what is missing.\n"
            "- Completion audit before you finish: re-read the objective above, list every deliverable and check each one against "
            "real evidence in the current state (files read back, commands run with their output, tests passing). Treat the "
            "conclusion as unproven until you have that evidence.\n"
            "- Only when the audit holds, call UpdateGoal with status \"complete\" and a checklist of {{requirement, evidence}}. "
            "Ending your answer without calling it does not end the goal: it will be continued.\n"
            "- GetGoal shows the objective, the time elapsed and the token usage whenever you need them.{language}"
        ),
        "goal.directive.continue": (
            "[System · Goal] Continuation {index} · {elapsed} elapsed. The goal is not complete yet. This is an automatic "
            "message, not the person writing: do not answer it, just keep working.\n\n"
            "Objective (unchanged, still the bar):\n{objective}\n\n"
            "{note}"
            "Keep working without asking the person anything; choose the most reasonable path. Before you stop, run the "
            "completion audit: re-read the objective, list every deliverable, check each against real evidence in the current "
            "state and treat the conclusion as unproven until you have it. When all of it is proven, call UpdateGoal with status "
            "\"complete\" and the checklist {{requirement, evidence}}. If only the person can unblock something, work around it "
            "first and declare \"blocked\" only if it persists.{language}"
        ),
        "goal.directive.note.no_tools": (
            "Your last turn used no tools and changed nothing: change your strategy. Act (read, run, edit, verify) instead of "
            "describing what you would do.\n\n"
        ),
        "goal.directive.note.retry": (
            "The previous attempt was cut short by a temporary failure ({code}). Check the current state before you redo anything.\n\n"
        ),
        "goal.directive.note.resume": "The person resumed this goal. Check what is still missing and finish it.\n\n",
        "goal.directive.note.recovered": (
            "The previous turn was lost (Orin restarted or the turn ended without a result). Check the current state and continue.\n\n"
        ),
        "goal.directive.language": "\n\nAnswer the person in {language}.",
        "goal.directive.objective_long": (
            "{excerpt}\n[…] (the objective has {chars} characters; this is only its beginning. The full text is the first message "
            "of this conversation (or the prompt file attached to it), and GetGoal returns it whole.)"
        ),
        "goal.first_message.long": (
            "{excerpt}\n\n[…] (the objective continues: it has {chars} characters. Read it whole with GetGoal before you start.)"
        ),
        "goal.directive.nudge": (
            "[System · Goal] No action for {minutes} minutes. Pick up the next step of the objective now; if you are stuck, change "
            "your strategy. Do not ask the person anything: choose the most reasonable path.{language}"
        ),
        "goal.elapsed.hm": "{hours}h {minutes}min",
        "goal.elapsed.m": "{minutes}min",
        "goal.elapsed.d": "{days}d {hours}h",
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
        "pulse.pending_reconciler.batch_intro": "I have {count} items waiting for you; I'll walk you through them a few at a time.",
        "pulse.pending_reconciler.seed_archived_one": "Archived 1 old pending item that had already expired.",
        "pulse.pending_reconciler.seed_archived_many": "Archived {count} old pending items that had already expired.",
        "pulse.pending_reconciler.single_prompt": "Want me to go ahead with this?",
        "pulse.pending_reconciler.ready_prompt": "Mark as reviewed?",
        "pulse.pending_reconciler.approve_chip": "Yes, go ahead",
        "pulse.pending_reconciler.ack_chip": "Got it",
        "pulse.pending_reconciler.snooze_chip": "Not now",
        "pulse.pending_reconciler.remind_later_chip": "Remind later",
        "pulse.pending_reconciler.reject_chip": "Dismiss",
        "pulse.action.snoozed_out": "Dismissed — you snoozed this 3 times.",
        "pulse.orchestrated_result.ready_header": "Finished: **{title}**",
        "pulse.orchestrated_result.failed_header": "Failed: **{title}**",
        "pulse.orchestrated_result.open_conversation": "Open conversation",
        "pulse.orchestrated_result.tainted_prefix": "External untrusted output (review carefully):",
        "pulse.orchestrated_result.empty_ready": "Run finished with no text summary.",
        "pulse.orchestrated_result.empty_failed": "Run failed before producing a result.",
        "pulse.orchestrated_result.close_prompt": "Result ready — mark as reviewed?",
        "pulse.orchestrated_result.ack_chip": "Got it",
        "pulse.orchestrated_result.discard_chip": "Dismiss",
        "pulse.orchestrated_result.blocked_body": "I need your input to continue: {reason}",
        "pulse.orchestrated_result.blocked_prompt": "How would you like to proceed?",
        "pulse.orchestrated_result.reply_here_chip": "Reply here",
        "pulse.orchestrated_result.reply_here_text": "About '{title}' ({initiative_id}): here is what you asked for — ",
        "pulse.orchestrated_result.dismiss_chip": "Never mind",
        # Discord 2.0 & cross-channel Pulse notifications
        "discord.test_confirmation": "Orin connected successfully to Discord! Your notifications and proactive Pulse updates are ready.",
        "discord.resolved_banner": "{outcome} via {surface} at {timestamp}",
        "discord.pulse.card.why_now": "Why now",
        "discord.pulse.card.branch": "Prepared branch",
        "discord.pulse.card.tainted_warning": "External source — review carefully before approving.",
        "discord.pulse.card.footer": "{pulse_name} · Initiative {initiative_id}",
        "discord.pulse.button.approve": "Approve",
        "discord.pulse.button.discuss_thread": "Discuss in thread",
        "discord.pulse.button.snooze": "Snooze",
        "discord.pulse.button.reject": "Dismiss",
        "discord.pulse.outcome.approved": "Approved",
        "discord.pulse.outcome.rejected": "Dismissed",
        "discord.pulse.outcome.snoozed": "Snoozed",
        "discord.pulse.outcome.cancelled": "Cancelled",
        "discord.pulse.outcome.resolved": "Resolved",
        "discord.pulse.already_resolved": "This item was already resolved.",
        "discord.pulse.thread_created": "Started discussion thread for **{title}**.",
        "discord.pulse.objective.title": "Suggested objective: {title}",
        "discord.pulse.objective.footer": "{pulse_name} · Objective {objective_id}",
        "discord.pulse.objective.confirm": "Confirm objective",
        "discord.pulse.objective.dismiss": "Dismiss",
        "discord.pulse.objective.confirmed": "Objective confirmed via {surface} at {timestamp}",
        "discord.pulse.objective.dismissed": "Objective dismissed via {surface} at {timestamp}",
        "discord.pulse.digest.header": "Daily Pulse Digest ({count} updates)",
        "discord.pulse.digest.empty": "No pending proactive updates for this digest.",
        "discord.pulse.digest.footer": "{pulse_name} · Quiet hours summary",
        "pulse.resolved_via.web": "Web",
        "pulse.resolved_via.desktop": "Desktop App",
        "pulse.resolved_via.android": "Mobile App",
        "pulse.resolved_via.mobile": "Mobile App",
        "pulse.resolved_via.discord": "Discord",
        "pulse.resolved_via.api": "API",
        "discord.slash.pulse.status_header": "**Pulse Status — {pulse_name}**",
        "discord.slash.pulse.status_line": "- State: **{status}** · Autonomy: **L{autonomy_level}** · Active objectives: **{objectives_count}** · Pending initiatives: **{pending_count}**",
        "discord.slash.pulse.not_found": "No Pulse found matching `{query}`.",
        "discord.slash.pulse.paused": "Pulse **{pulse_name}** has been paused.",
        "discord.slash.pulse.resumed": "Pulse **{pulse_name}** is active again.",
        "discord.slash.pulse.goal_added": "Added objective to **{pulse_name}**: {title}",
        "discord.slash.pulse.goal_required": "Provide a title for the new objective (`/pulse goal title:...`).",
        "discord.slash.pulse.ask_required": "Provide a message for Pulse (`/pulse ask message:...`).",
        "discord.slash.pulse.ask_queued": "Sent to **{pulse_name}** (`{conversation_id}` · turn `{turn_id}`)",
        "discord.slash.chat.message_required": "Provide a message to chat with Orin (`/chat message:...`).",
        "discord.slash.chat.started": "Message delivered to **{pulse_name}** (`{conversation_id}` · turn `{turn_id}`)",
    },
    "pt-BR": {
        # /goal errors and evaluator messages
        "GOAL_OBJECTIVE_INVALID": "O objetivo deve ter de 1 a {max_chars} caracteres.",
        "GOAL_MAX_TOKENS_INVALID": "O teto de tokens deve ser de pelo menos {min_tokens}.",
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
        "goal.notify.done": "Objetivo cumprido: {objective}",
        "goal.notify.blocked": "Objetivo bloqueado, precisa de você: {objective}",
        "goal.notify.recovered": "O objetivo estava sem turno ativo (o Orin reiniciou ou um turno se perdeu); foi retomado. {objective}",
        "goal.notify.retry_exhausted": "Objetivo parado depois de {attempts} turnos seguidos com falha. Use Continuar para tentar de novo: {objective}",
        "goal.notify.unrecoverable": "Objetivo parado, tentar de novo não resolve ({code}). Corrija e continue: {objective}",
        "goal.notify.quota_wait": "Limite de uso atingido: o objetivo retoma sozinho às {at}. {objective}",
        "goal.notify.budget": "Objetivo pausado: o orçamento de tokens acabou. {objective}",
        "goal.notify.idle_nudge": "O agente do objetivo ficou {minutes} min sem agir; cutuquei para ele voltar ao trabalho. {objective}",
        "goal.notify.idle_stuck": "O agente do objetivo segue parado depois de {nudges} cutucadas ({minutes} min sem ação). Dê uma olhada: {objective}",
        "goal.stop.turn_failed": "Um turno falhou e o objetivo ficou parado.",
        "goal.stop.turn_cancelled": "Parado por você; retome para continuar.",
        "goal.stop.waiting_user": "Aguardando a sua resposta.",
        "goal.stop.reconciliation": "Um turno precisa de uma decisão sobre seus efeitos.",
        "goal.stop.retry_exhausted": "Parado depois de turnos demais seguidos com falha.",
        "goal.stop.unrecoverable": "Parado por um erro que tentar de novo não resolve.",
        "goal.stop.blocked": "O agente declarou um bloqueio que precisa de você.",
        "goal.stop.send_failed": "Não foi possível iniciar o próximo turno.",
        "goal.retry.backoff": "Falha temporária ({code}); nova tentativa às {at}.",
        "goal.retry.quota": "Limite de uso; nova tentativa às {at}.",
        "goal.idle.nudged": "Sem ação há {minutes} min; o agente foi cutucado.",
        "goal.continuation.chip": "Objetivo: continuação {index}",
        "goal.directive.start": (
            "[Modo objetivo] A pessoa iniciou um objetivo para esta conversa. Trabalhe até cumpri-lo por completo, em quantos turnos "
            "forem necessários; não há limite de turnos nem de tempo.\n\n"
            "Objetivo (mantenha intacto; nunca redefina o sucesso em torno de uma tarefa menor):\n{objective}\n\n"
            "Como trabalhar:\n"
            "- Não pare para perguntar nem para pedir confirmação. Escolha o caminho mais razoável, diga em uma frase o que decidiu e "
            "siga em frente. Se só a pessoa puder fornecer algo, termine todo o resto primeiro e explique o que falta.\n"
            "- Auditoria de conclusão antes de encerrar: releia o objetivo acima, liste cada entregável e confira cada um contra "
            "evidência real do estado atual (arquivos relidos, comandos rodados com a saída, testes passando). Trate a conclusão como "
            "não provada até ter essa evidência.\n"
            "- Só quando a auditoria fechar, chame UpdateGoal com status \"complete\" e um checklist de {{requirement, evidence}}. "
            "Terminar a resposta sem chamá-la não encerra o objetivo: ele será continuado.\n"
            "- GetGoal mostra o objetivo, o tempo decorrido e o uso de tokens quando precisar.{language}"
        ),
        "goal.directive.continue": (
            "[Sistema · Goal] Continuação {index} · {elapsed} decorridos. O objetivo ainda não foi cumprido. Esta é uma mensagem "
            "automática, não é a pessoa escrevendo: não responda a ela, apenas siga trabalhando.\n\n"
            "Objetivo (inalterado, continua sendo a meta):\n{objective}\n\n"
            "{note}"
            "Siga trabalhando sem perguntar nada à pessoa; escolha o caminho mais razoável. Antes de parar, faça a auditoria de "
            "conclusão: releia o objetivo, liste cada entregável, confira cada um contra evidência real do estado atual e trate a "
            "conclusão como não provada até tê-la. Quando tudo estiver provado, chame UpdateGoal com status \"complete\" e o checklist "
            "{{requirement, evidence}}. Se só a pessoa puder destravar algo, contorne primeiro e declare \"blocked\" apenas se persistir.{language}"
        ),
        "goal.directive.note.no_tools": (
            "Seu último turno não usou ferramentas e não mudou nada: mude a estratégia. Aja (leia, rode, edite, verifique) em vez de "
            "descrever o que faria.\n\n"
        ),
        "goal.directive.note.retry": (
            "A tentativa anterior foi interrompida por uma falha temporária ({code}). Confira o estado atual antes de refazer algo.\n\n"
        ),
        "goal.directive.note.resume": "A pessoa retomou este objetivo. Confira o que ainda falta e conclua.\n\n",
        "goal.directive.note.recovered": (
            "O turno anterior se perdeu (o Orin reiniciou ou o turno acabou sem resultado). Confira o estado atual e continue.\n\n"
        ),
        "goal.directive.language": "\n\nResponda à pessoa em {language}.",
        "goal.directive.objective_long": (
            "{excerpt}\n[…] (o objetivo tem {chars} caracteres; este é só o começo. O texto completo é a primeira mensagem desta "
            "conversa (ou o arquivo de prompt anexado a ela), e o GetGoal devolve o objetivo inteiro.)"
        ),
        "goal.first_message.long": (
            "{excerpt}\n\n[…] (o objetivo continua: ele tem {chars} caracteres. Leia o texto inteiro com o GetGoal antes de começar.)"
        ),
        "goal.directive.nudge": (
            "[Sistema · Goal] Sem nenhuma ação há {minutes} minutos. Retome agora o próximo passo do objetivo; se travou, mude a "
            "estratégia. Não pergunte nada à pessoa: escolha o caminho mais razoável.{language}"
        ),
        "goal.elapsed.hm": "{hours}h {minutes}min",
        "goal.elapsed.m": "{minutes}min",
        "goal.elapsed.d": "{days}d {hours}h",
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
        "pulse.pending_reconciler.batch_intro": "Tenho {count} coisas esperando você; vou te mostrando aos poucos.",
        "pulse.pending_reconciler.seed_archived_one": "Arquivei 1 pendência antiga que já tinha passado do prazo.",
        "pulse.pending_reconciler.seed_archived_many": "Arquivei {count} pendências antigas que já tinham passado do prazo.",
        "pulse.pending_reconciler.single_prompt": "Quer que eu siga com isso agora?",
        "pulse.pending_reconciler.ready_prompt": "Marcar como visto?",
        "pulse.pending_reconciler.approve_chip": "Sim, pode fazer agora",
        "pulse.pending_reconciler.ack_chip": "Ok, visto",
        "pulse.pending_reconciler.snooze_chip": "Agora não",
        "pulse.pending_reconciler.remind_later_chip": "Lembrar depois",
        "pulse.pending_reconciler.reject_chip": "Descartar",
        "pulse.action.snoozed_out": "Dispensei, você adiou 3 vezes.",
        "pulse.orchestrated_result.ready_header": "Concluído: **{title}**",
        "pulse.orchestrated_result.failed_header": "Falhou: **{title}**",
        "pulse.orchestrated_result.open_conversation": "Abrir conversa",
        "pulse.orchestrated_result.tainted_prefix": "Conteúdo externo não confiável (revise com atenção):",
        "pulse.orchestrated_result.empty_ready": "Execução concluída sem resumo textual.",
        "pulse.orchestrated_result.empty_failed": "A execução falhou antes de gerar um resultado.",
        "pulse.orchestrated_result.close_prompt": "Resultado pronto — marcar como visto?",
        "pulse.orchestrated_result.ack_chip": "Ok, visto",
        "pulse.orchestrated_result.discard_chip": "Descartar",
        "pulse.orchestrated_result.blocked_body": "Preciso de uma informação sua para continuar: {reason}",
        "pulse.orchestrated_result.blocked_prompt": "Como você prefere seguir?",
        "pulse.orchestrated_result.reply_here_chip": "Responder aqui",
        "pulse.orchestrated_result.reply_here_text": "Sobre '{title}' ({initiative_id}): segue a informação que faltava — ",
        "pulse.orchestrated_result.dismiss_chip": "Deixar pra lá",
        # Discord 2.0 & cross-channel Pulse notifications
        "discord.test_confirmation": "Orin conectado com sucesso ao Discord! Suas notificações e atualizações proativas do Pulse estão prontas.",
        "discord.resolved_banner": "{outcome} via {surface} em {timestamp}",
        "discord.pulse.card.why_now": "Por que agora",
        "discord.pulse.card.branch": "Branch preparada",
        "discord.pulse.card.tainted_warning": "Fonte externa — revise com atenção antes de aprovar.",
        "discord.pulse.card.footer": "{pulse_name} · Iniciativa {initiative_id}",
        "discord.pulse.button.approve": "Aprovar",
        "discord.pulse.button.discuss_thread": "Discutir na thread",
        "discord.pulse.button.snooze": "Adiar",
        "discord.pulse.button.reject": "Dispensar",
        "discord.pulse.outcome.approved": "Aprovada",
        "discord.pulse.outcome.rejected": "Dispensada",
        "discord.pulse.outcome.snoozed": "Adiada",
        "discord.pulse.outcome.cancelled": "Cancelada",
        "discord.pulse.outcome.resolved": "Resolvida",
        "discord.pulse.already_resolved": "Este item já foi resolvido.",
        "discord.pulse.thread_created": "Thread de discussão criada para **{title}**.",
        "discord.pulse.objective.title": "Objetivo sugerido: {title}",
        "discord.pulse.objective.footer": "{pulse_name} · Objetivo {objective_id}",
        "discord.pulse.objective.confirm": "Confirmar objetivo",
        "discord.pulse.objective.dismiss": "Dispensar",
        "discord.pulse.objective.confirmed": "Objetivo confirmado via {surface} em {timestamp}",
        "discord.pulse.objective.dismissed": "Objetivo dispensado via {surface} em {timestamp}",
        "discord.pulse.digest.header": "Resumo Diário do Pulse ({count} atualizações)",
        "discord.pulse.digest.empty": "Nenhuma atualização proativa pendente neste resumo.",
        "discord.pulse.digest.footer": "{pulse_name} · Resumo do horário de silêncio",
        "pulse.resolved_via.web": "Web",
        "pulse.resolved_via.desktop": "App Desktop",
        "pulse.resolved_via.android": "App Mobile",
        "pulse.resolved_via.mobile": "App Mobile",
        "pulse.resolved_via.discord": "Discord",
        "pulse.resolved_via.api": "API",
        "discord.slash.pulse.status_header": "**Status do Pulse — {pulse_name}**",
        "discord.slash.pulse.status_line": "- Estado: **{status}** · Autonomia: **L{autonomy_level}** · Objetivos ativos: **{objectives_count}** · Iniciativas pendentes: **{pending_count}**",
        "discord.slash.pulse.not_found": "Nenhum Pulse encontrado para `{query}`.",
        "discord.slash.pulse.paused": "O Pulse **{pulse_name}** foi pausado.",
        "discord.slash.pulse.resumed": "O Pulse **{pulse_name}** voltou a ficar ativo.",
        "discord.slash.pulse.goal_added": "Objetivo adicionado a **{pulse_name}**: {title}",
        "discord.slash.pulse.goal_required": "Informe um título para o novo objetivo (`/pulse goal title:...`).",
        "discord.slash.pulse.ask_required": "Informe uma mensagem para o Pulse (`/pulse ask message:...`).",
        "discord.slash.pulse.ask_queued": "Enviado para **{pulse_name}** (`{conversation_id}` · turno `{turn_id}`)",
        "discord.slash.chat.message_required": "Informe uma mensagem para conversar com o Orin (`/chat message:...`).",
        "discord.slash.chat.started": "Mensagem entregue para **{pulse_name}** (`{conversation_id}` · turno `{turn_id}`)",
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
