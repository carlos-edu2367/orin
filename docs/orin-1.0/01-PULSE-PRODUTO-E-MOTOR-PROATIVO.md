# 01 — Pulse: Produto, Domínio e Motor Proativo (`agentos.pulse`)

## 1. Visão do Produto e Substituição do Orin Friend

Na interface do usuário, a funcionalidade chama-se apenas **Pulse** (internamente no backend, pacote `src/agentos/pulse/`). O Pulse substitui integralmente o antigo **Orin Friend** (`src/agentos/api/friend_routes.py`, `src/agentos/memory/friend_persona.py` e `FriendSoulDrawer.tsx`), preservando o que havia de valioso — vínculo evolutivo, rubrica transparente de personalidade (`SOUL.md`), memória afetiva/episódica e conversa natural por voz ou texto — mas mudando a natureza da relação:

- **De reativo para proativo:** em vez de esperar um comando, o Pulse acompanha a direção do usuário, detecta mudanças nos projetos e objetivos, avalia oportunidades com rigor anti-ruído e mobiliza os agentes especialistas do Orin.
- **Continuidade real estilo Dots:** conversas casuais alimentam objetivos sugeridos; sessões travadas de código não caem no esquecimento; descobertas técnicas ou estratégicas amadurecem em segundo plano e aguardam o usuário em um Feed limpo de iniciativas acionáveis.
- **Sem teatro artificial:** o Pulse não finge emoções exageradas nem inventa trabalho para parecer ocupado. Quando nada relevante mudou, permanecer em silêncio e não gastar tokens é o comportamento correto.
- **Útil de fábrica para pessoas não-técnicas (e poderoso para engenheiros):** o Pulse não é restrito a programação. Ele já nasce pronto para ajudar qualquer pessoa em metas pessoais, estudos, pesquisas de mercado, organização de negócios, leitura de documentos/planilhas e lembretes inteligentes — acionando ferramentas de engenharia (`Orin Code` / Git) apenas quando o projeto for de software.
- **Multilíngue universal (`response_language` livre):** enquanto os botões da interface usam `en` (nativo) ou `pt-BR`, o Pulse conversa por voz/texto, escreve iniciativas, resume descobertas e mantém memórias no **idioma de preferência do usuário** (qualquer idioma do mundo, ex.: Inglês, Português, Espanhol, Japonês, Francês, Alemão, etc., ou acompanhando automaticamente o idioma da conversa).

---

## 2. Arquitetura Multi-Pulse por Perfil (`Principal + Extras`)

Cada perfil de usuário (`users.user_id`) opera com uma topologia hierárquica clara de Pulses:

### 2.1 Pulse Principal (`is_primary = true`)
- Todo perfil possui exatamente **1 Pulse Principal**, criado automaticamente no onboarding (ou migrado a partir do antigo `user_friend_personas` do usuário).
- Detém a **visão holística do perfil**: lê a memória biográfica e direcional global do usuário (`scope='user'` e `scope='project'` autorizados), acompanha todos os projetos não atribuídos exclusivamente a outro Pulse e serve como interlocutor padrão no app mobile e na home do Pulse.
- Não pode ser excluído (apenas pausado, renomeado, reconfigurado ou ter sua memória/personalidade redefinida).

### 2.2 Pulses Extras / Especialistas (`is_primary = false`)
- O usuário pode criar quantos Pulses adicionais desejar dentro do seu perfil (ex.: **Pulse KinoBy** focado em produto/lançamento, **Pulse Infra** monitorando servidores e repositórios críticos, **Pulse Estudos** acompanhando artigos e aprendizados).
- **Compartilhamento controlado de contexto:** cada Pulse Extra herda leitura somente-leitura do contexto base do usuário (preferências gerais de comunicação, idioma, fuso horário e restrições globais), mas opera sobre um **escopo explícito de projetos (`project_ids`) e objetivos (`pulse_objectives`)** vinculados a ele.
- **Criação em 1 clique com Templates Prontos (*Zero-Config*):** para que usuários não-técnicos não precisem configurar nada do zero, a galeria oferece templates prontos (*Personal Co-Pilot*, *Business & Operations*, *Study & Research*, *Content & Creative*, *Finance & Routine*, *Software & Infra*) já com avatar, ritmo, instruções e capacidades calibrados — além da criação livre em 1 frase (*"Create a Pulse to track my trip to Japan"*).
- **Personalização independente por Pulse (com vocabulário humano na UI):**
  - Nome de exibição (`display_name`), apelido pelo qual chama o usuário (`user_nickname`) e **idioma de resposta opcional (`response_language`)** (herda o idioma preferido do perfil por padrão, mas permite criar, por exemplo, um Pulse dedicado a praticar outro idioma).
  - Mascote próprio (qualquer preset da família *Orbs Luminosos* ou *Mascotes Figurativos*, paleta de cores, refração, partículas e timbre de voz TTS multilíngue).
  - **Personalidade & Tom** (vetor `traits` de 7 dimensões com piso anti-bajulação `candor >= 0.50`; editável por controles visuais simples na UI padrão e sincronizado em `<user_dir>/pulses/<slug>/SOUL.md` para usuários avançados, com rubrica de sistema compilada em inglês neutro + `<LanguagePolicy>` em vez do antigo PT-BR fixo).
  - **Nível de proatividade** (`0` a `4`), **Ritmo de Atividade** (*Light · Balanced · Intensive*, mapeado internamente para orçamento de tokens) e janela própria de **Horário de Silêncio** (`Quiet Hours`).
  - Roteamento próprio de notificações (ex.: canal/thread dedicado no Discord e filtro próprio de Push no APK).

---

## 3. Compreensão Direcional: O Grafo de Objetivos

Fatos estáticos ("usa Python 3.13") não bastam para proatividade útil. O Pulse mantém um **Grafo Direcional do Usuário** composto por objetivos vivos (`pulse_objectives`):

| Origem | Comportamento | Regra de Governança |
| --- | --- | --- |
| **Explícito (`declared`)** | Criado pelo usuário na UI do Pulse, por voz/chat ("acompanhe o lançamento do KinoBy até sexta") ou derivado de um `/goal` de longo prazo. | Entra como `active` com o nível de autonomia do Pulse (ou override específico do objetivo). |
| **Inferido (`inferred`)** | Detectado na etapa de Reflexão a partir de conversas recentes em Chat ou Orin Code (ex.: dor recorrente com chargeback ou gargalo de build). | Entra **obrigatoriamente como `suggested`**. Nunca autoriza execução autônoma antes de confirmação do usuário (1 toque: *Acompanhar*, *Editar* ou *Ignorar*). |

### Evolução e Decaimento Temporal
- Cada objetivo possui `priority` (`critical`, `high`, `normal`, `low`), `horizon` (`short_term`, `mid_term`, `long_term`, `ongoing`), vínculo opcional a `project_id` e `freshness_score` (`0.0` a `1.0`).
- Objetivos sem sinais de atividade por `N` dias sofrem decaimento gradual de prioridade; ao cruzar o limiar de estagnação, o Pulse gera um único card discreto perguntando se o objetivo deve ser **arquivado**, **pausado** ou **retomado**, evitando perseguir metas abandonadas.

---

## 4. O Ciclo Cognitivo de 6 Etapas

O motor proativo roda no processo scheduler/worker (`src/agentos/pulse/engine.py`) e segue estritamente seis fases auditáveis:

```text
[1. OBSERVAR] ---> (Zero-LLM Delta Gate: houve mudanca relevante e ha cota?)
                         |
                         +--- Nao ---> Silencio (custo zero de LLM, registra heartbeat leve)
                         |
                         v Sim
[2. REFLETIR] ---> Modelo leve/configurado cruza deltas com Objetivos Ativos + Memoria
                         |
                         v
[3. DECIDIR]  ---> Score Multidimensional + Nivel de Autonomia (0..4) + Deduplicacao/Fadiga
                         |
                         +--- Ignorar / Adiar ---> Registra motivo auditavel (sem notificar)
                         +--- Nivel 1 / Pede permissao ---> Publica Card de Sugestao/Aprovacao
                         |
                         v Nivel >= 2 e dentro das permissoes
[4. PLANEJAR] ---> Define escopo, limite de tokens, reversibilidade e seleciona Agentes
                         |
                         v
[5. AGIR]     ---> Orquestra sessao isolada (Explorer / Claude / Antigravity / Codex)
                   Monitora via pulse_session_watches -> Consolida resultado no Feed/Canais
                         |
                         v
[6. APRENDER] ---> Captura feedback explicito/implicito e ajusta pesos de relevancia por topico
```

### 4.1 Etapa 1 — Observar (*Zero-LLM Delta Collectors*)
A verificação periódica padrão roda a cada **15 minutos** (adaptativa conforme atividade e configurável por Pulse), mas **não invoca nenhum modelo de linguagem** por padrão. Coletores determinísticos em Python inspecionam cursores incrementais (`pulse_observation_cursors`):
1. **Cursor de Conversas & Compromissos:** novos turnos encerrados em `Orin Chat` e `Orin Code` desde o último checkpoint (perguntas em aberto, decisões adiadas, prazos mencionados em conversa casual por voz/texto ou turnos encerrados em erro/interrupção).
2. **Cursor de Arquivos, Documentos & Projetos:** novos PDFs, planilhas, imagens ou notas adicionados à área de arquivos do projeto (`profile_files` — essencial para usuários não-técnicos), além de commits, branches ou verificações (`code_mode_checks`) quando o projeto for um repositório de código.
3. **Cursor de Objetivos, Prazos e `/goal`:** proximidade de datas-alvo (`target_date`) em `pulse_objectives`, rotinas recorrentes criadas por conversa e execuções de `/goal` estacionadas ou concluídas.
4. **Cursor de Monitores Externos Simplificados:** tópicos web, páginas, feeds ou conectores 1-clique (agenda, documentos, tarefas) vinculados a um objetivo ativo sem exigir configuração técnica de MCP/cron.

Se todos os coletores retornarem `delta == 0`, o ciclo termina em milissegundos com **zero tokens gastos**.

### 4.2 Etapa 2 — Refletir (Avaliação Contextual vs. Reflexão Profunda)
- **Reflexão Incremental (sob demanda de delta):** usa um modelo rápido/econômico configurável (ex.: modelo local via Ollama/OmniRoute, Gemini Flash ou Claude Sonnet) recebendo apenas o resumo compacto dos deltas + objetivos ativos + últimas iniciativas para evitar repetição.
- **Reflexão Profunda (a cada ~6 horas ou na janela noturna junto ao `autoDream`):** consolida padrões entre conversas desconexas, sugere atualização de objetivos, detecta bloqueios estruturais e prepara o *Resumo Diário / Matinal* quando houver material digno de leitura.

### 4.3 Etapa 3 — Decidir (Matriz de Qualidade e Anti-Ruído)
Toda candidata a iniciativa recebe pontuação estruturada (`0.0` a `1.0`) em sete critérios antes de existir para o usuário:
1. `relevance`: conexão direta com um `pulse_objective` ativo.
2. `impact`: benefício prático concreto (tempo poupado, bug evitado, descoberta acionável).
3. `urgency`: sensibilidade temporal (bloqueio imediato vs. ideia que pode ir para o resumo diário).
4. `confidence`: solidez das evidências observadas.
5. `cost_fit`: compatibilidade com a cota atual de assinatura (`subscription_quota_snapshots`) e orçamento do Pulse.
6. `reversibility`: garantia de que a ação não altera estado produtivo irreversível.
7. `novelty`: ausência de iniciativa semanticamente equivalente nos últimos `K` dias (hash/embedding contra `pulse_initiatives`).

**Regras de contenção obrigatórias:**
- Se o usuário estiver interagindo ativamente em uma sessão `Orin Code` ao vivo que já consome o mesmo workspace ou cota crítica do provedor, o Pulse cede prioridade imediatamente e adia iniciativas concorrentes.
- Se `composite_score < threshold` (ajustável pela calibração de feedback), a candidata é descartada silenciosamente ou arquivada no log interno de transparência ("Por que o Pulse não agiu").

### 4.4 Etapa 4 e 5 — Planejar e Orquestrar Especialistas
O diferencial central do Pulse é **orquestrar os agentes do Orin**, não fazer tudo sozinho:

| Tipo de Iniciativa | Agente Orquestrado Padrão | Isolamento & Entrega para o Usuário |
| --- | --- | --- |
| Pesquisa de mercado, estudos, viagens, comparativos, notícias e documentação | `Explorer` (`read_only` + Web Search/Fetch) | Sessão efêmera sem escrita em projeto; entrega resumo claro com fontes no idioma do usuário |
| Análise de PDFs/planilhas, rascunhos de propostas/conteúdo, planos de ação ou relatórios | Agente de Síntese / `Claude` (`read_only` + `send_file`) | Gera documentos, planilhas ou rascunhos prontos para baixar/revisar em 1 clique (zero jargão técnico) |
| Diagnóstico arquitetural, revisão de segurança/regressão, plano técnico (projetos de código) | `Claude` (`read_only` ou `Plan`) | Leitura do repositório; produz parecer/especificação |
| Protótipo, correção de bug ou melhoria de performance em software (Nível ≥ 3) | `Antigravity` ou `Codex` (`worktree` isolada) | **Sempre em Git Worktree dedicada** (`pulse/<initiative-slug>`), nunca na branch ativa do usuário |

> **Regra de UX Adaptativa nos Cards:** Ações técnicas como `Approve Worktree` ou `Open in Orin Code` **só aparecem** quando a iniciativa pertence a um projeto de software. Para iniciativas pessoais, de estudos ou negócios, os botões são sempre humanos e diretos (`Read Summary`, `Download File`, `Refine in Chat`, `Approve`, `Snooze`).

Toda sessão aberta pelo Pulse nasce marcada com `initiator_kind = "pulse"` na trilha de auditoria (`0071_audit_attempts_and_initiator_kind.py`), respeitando a regra de turno não-supervisionado: qualquer tool call que exija aprovação humana (`ask`) suspende a iniciativa para o estado `awaiting_approval` e emite um card claro de decisão para o usuário (Web, Push APK e Discord).

### 4.5 Etapa 6 — Aprender com o Feedback
- Ações explícitas no card (`approve`, `helpful`, `not_relevant`, `too_frequent`, `snooze`, `reject`) e correções conversacionais ("pare de me mandar notícias genéricas de LLM, foque só em modelos que rodam em 16GB VRAM") geram registros em `pulse_feedback_signals`.
- O adjudicador atualiza os pesos de preferência por categoria/tag (`pulse_preference_weights`) e pode propor refinamento nas `style_notes` do Pulse.
- **Invariante de segurança:** feedback e aprendizado ajustam apenas **relevância, frequência e estilo**; jamais elevam `autonomy_level` nem criam regras permissivas no `PermissionEngine`.

---

## 5. Níveis de Autonomia e Fronteiras de Segurança

Configuráveis globalmente no Pulse e sobrescrevíveis por Projeto ou por Objetivo:

| Nível | Nome | O que o Pulse pode fazer sem perguntar antes | O que exige aprovação explícita |
| --- | --- | --- | --- |
| **0** | **Reativo** | Nada em background; responde apenas quando chamado por chat/voz. | Qualquer iniciativa proativa. |
| **1** | **Observador** | Executa coletores leves e reflexão curta; publica sugestões e alertas no Feed. | Iniciar sessões de pesquisa profunda, subagentes ou tocar em arquivos. |
| **2** | **Proativo (Padrão)** | Pesquisa web/código (`read_only`), analisa falhas, delega investigações ao `Explorer`/`Claude` e prepara propostas detalhadas. | Modificar código, criar branches/worktrees, rodar comandos mutáveis ou ações externas. |
| **3** | **Autônomo Supervisionado** | Tudo do Nível 2 + cria worktrees isoladas, roda testes/builds no sandbox e prepara PRs/patches prontos para revisão. | Merge na branch principal, deploy, envio de mensagens a terceiros, gastos extras, exclusões. |
| **4** | **Autonomia Avançada** | Tudo do Nível 3 + conduz objetivos multi-etapas ao longo de dias, reordena prioridades de pesquisa e encadeia revisões (`verifier`) dentro do orçamento fixado. | Operações destrutivas, acesso a segredos sensíveis, publicações externas e extrapolação de orçamento. |

**Proteção contra Prompt Injection Indireta (Taint Propagation):**
Qualquer dado vindo de pesquisa web, e-mail, issue externa, repositório de terceiros ou MCP marca o turno de reflexão/pesquisa como `tainted` (`src/agentos/permissions/taint.py`). Uma iniciativa originada de contexto `tainted` **nunca** dispara execução automática de Nível 3/4 sem aprovação humana explícita no card.

---

## 6. Modelo de Dados (Migrações Alembic `0081+`)

Cadeia linear estrita a partir da revisão `0080_discord_channel_routes.py`, compatível com SQLite (`render_as_batch=True`) e Postgres, com `downgrade()` reversível:

### 6.1 `pulse_instances` (substitui e estende `user_friend_personas`)
- `pulse_id` (`String(64)`, PK — ex.: `pulse_...`)
- `user_id` (`String(255)`, NOT NULL, indexado)
- `slug` (`String(64)`, NOT NULL — único por `(user_id, slug)`)
- `is_primary` (`Boolean`, NOT NULL — índice único parcial garantindo 1 primário por `user_id`)
- `display_name` (`String(80)`, NOT NULL, default `"Pulse"`)
- `user_nickname` (`String(80)`, nullable)
- `response_language` (`String(32)`, nullable — quando `NULL`, herda `users.preferred_language`; aceita `"auto"` ou qualquer idioma humano/BCP-47, ex.: `"en"`, `"pt-BR"`, `"es"`, `"ja"`, `"fr"`, `"de"`)
- `template_id` (`String(48)`, nullable — ex.: `'personal'`, `'business'`, `'research'`, `'creative'`, `'engineering'`)
- `role_summary` (`String(280)`, nullable — foco do Pulse Extra, ex.: `"Product launch & operations"`)
- `status` (`String(24)`, NOT NULL — `'active' | 'paused' | 'sleeping' | 'quota_limited'`)
- `autonomy_level` (`Integer`, NOT NULL, default `2`, check `0 <= autonomy_level <= 4`)
- `mascot_family` (`String(24)`, NOT NULL — `'orb' | 'mascot'`)
- `mascot_preset` (`String(48)`, NOT NULL — ex.: `'aura'`, `'prism'`, `'nebula'`, `'orin_glass'`, `'orin_soft3d'`)
- `mascot_config_json` (`JSON`, NOT NULL — cores primária/secundária, refração, partículas, expressão, voz TTS)
- `traits_json` (`JSON`, NOT NULL — vetor de 7 traits herdado de `friend_persona.py`)
- `bond_stage` (`String(32)`, NOT NULL, default `'buddy'`)
- `affinity_score` (`Float`, NOT NULL, default `25.0`)
- `style_notes_json` (`JSON`, NOT NULL)
- `scoped_project_ids_json` (`JSON`, NOT NULL, default `[]` — vazio no primário = todos os projetos permitidos)
- `reflection_provider` / `reflection_model_id` (`String`, nullable — fallback inteligente para modelo econômico disponível)
- `daily_token_budget` (`Integer`, NOT NULL, default `250000`)
- `check_interval_minutes` (`Integer`, NOT NULL, default `15`, check `>= 15`)
- `deep_reflect_hours` (`Integer`, NOT NULL, default `6`)
- `quiet_hours_json` (`JSON`, nullable — `{ "enabled": true, "start": "23:00", "end": "07:30", "timezone": "America/Sao_Paulo" }`)
- `primary_conversation_id` (`String(255)`, nullable — conversa contínua principal desse Pulse)
- `created_at`, `updated_at`, `last_observed_at`, `last_reflected_at` (`DateTime(timezone=True)`)

### 6.2 `pulse_objectives`
- `objective_id` (`String(64)`, PK), `user_id` (`String(255)`), `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE)
- `project_id` (`String(255)`, nullable)
- `title` (`String(160)`, NOT NULL), `description` (`Text`, NOT NULL)
- `source_kind` (`String(24)` — `'declared' | 'inferred' | 'goal_bridge'`)
- `source_conversation_id` (`String(255)`, nullable)
- `status` (`String(24)` — `'suggested' | 'active' | 'paused' | 'completed' | 'archived'`)
- `priority` (`String(16)` — `'critical' | 'high' | 'normal' | 'low'`)
- `autonomy_override` (`Integer`, nullable, check `0..4`)
- `freshness_score` (`Float`, NOT NULL, default `1.0`)
- `last_signal_at`, `target_date`, `created_at`, `updated_at`

### 6.3 `pulse_initiatives`
- `initiative_id` (`String(64)`, PK), `user_id` (`String(255)`), `pulse_id` (`String(64)`), `objective_id` (`String(64)`, nullable), `project_id` (`String(255)`, nullable)
- `kind` (`String(32)` — `'discovery' | 'proposal' | 'investigation' | 'code_preparation' | 'blocked_followup' | 'objective_suggestion' | 'daily_digest'`)
- `state` (`String(32)` — `'evaluating' | 'running' | 'awaiting_approval' | 'ready' | 'approved' | 'rejected' | 'snoozed' | 'cancelled' | 'failed'`)
- `urgency` (`String(16)` — `'immediate' | 'normal' | 'digest'`)
- `title` (`String(180)`, NOT NULL)
- `summary_markdown` (`Text`, NOT NULL — texto direto, sem raciocínio interno cru)
- `why_now` (`String(400)`, NOT NULL — explicação transparente da origem e relevância)
- `scores_json` (`JSON`, NOT NULL — relevância, impacto, urgência, confiança, custo)
- `orchestrated_conversation_id` (`String(255)`, nullable — link direto para abrir a sessão do subagente/worktree)
- `worktree_branch` (`String(160)`, nullable)
- `agents_involved_json` (`JSON`, NOT NULL — ex.: `["explorer", "claude"]`)
- `tokens_spent` (`Integer`, NOT NULL, default `0`)
- `tainted` (`Boolean`, NOT NULL, default `false`)
- `actions_schema_json` (`JSON`, NOT NULL — botões disponíveis: aprovar worktree, abrir diff, criar chat, arquivar)
- `resolved_via` (`String(24)`, nullable — `'web' | 'desktop' | 'android' | 'discord'`)
- `resolved_at`, `snoozed_until`, `created_at`, `updated_at`

### 6.4 `pulse_observation_cursors` & `pulse_feedback_signals`
- `pulse_observation_cursors`: guarda o último offset/timestamp observado por `(pulse_id, collector_name)` para garantir coleta O(delta) sem varreduras caras.
- `pulse_feedback_signals`: guarda `(signal_id, user_id, pulse_id, initiative_id, signal_kind, topic_tags_json, note, created_at)` alimentando a matriz `pulse_preference_weights`.

---

## 7. Contratos de API REST e Eventos SSE

Todas as rotas exigem autenticação por perfil e devem ser registradas em `tests/integration/api/test_profile_isolation.py` com garantia de retorno `404` quando outro perfil tentar acessar um `pulse_id`, `objective_id` ou `initiative_id` alheio:

| Método e Rota | Classificação Isolamento | Descrição |
| --- | --- | --- |
| `GET /v1/pulses` | `LISTING` | Lista o Pulse Principal + Pulses Extras do perfil ativo com estado em tempo real e contadores pendentes. |
| `POST /v1/pulses` | `CREATE` | Cria um novo Pulse Extra personalizado no perfil. |
| `GET /v1/pulses/{pulse_id}` | `OWNED` | Detalhes completos do Pulse, mascote, rubrica `SOUL`, orçamento e objetivos ativos. |
| `PATCH /v1/pulses/{pulse_id}` | `OWNED` | Atualiza nome, mascote, autonomia, projetos vinculados, modelo de reflexão, orçamento ou pausa/retoma. |
| `DELETE /v1/pulses/{pulse_id}` | `OWNED` | Remove um Pulse Extra (recusa `409` se `is_primary=true`). |
| `POST /v1/pulses/{pulse_id}/soul/sync` | `OWNED` | Sincroniza `SOUL.md` bidirecional do Pulse específico. |
| `POST /v1/pulses/{pulse_id}/conversation/ensure` | `OWNED` | Garante/retorna a conversa contínua principal daquele Pulse. |
| `GET /v1/pulses/feed` | `LISTING` | Feed unificado ou filtrado por `pulse_id`, `state` e `project_id` (paginado por cursor para Web e APK). |
| `POST /v1/pulses/initiatives/{initiative_id}/decision` | `OWNED` | Executa decisão 1-toque (`approve`, `reject`, `snooze`, `cancel`, `feedback`) e propaga sincronização cross-channel. |
| `POST /v1/pulses/{pulse_id}/reflect-now` | `OWNED` | Dispara manualmente um ciclo imediato de observação/reflexão sob pedido do usuário. |
| `GET /v1/pulses/objectives` / `POST /v1/pulses/objectives` | `LISTING` / `CREATE` | Lista e declara objetivos do usuário vinculados a um Pulse. |
| `PATCH /v1/pulses/objectives/{objective_id}` | `OWNED` | Confirma objetivo sugerido, altera prioridade/autonomia, conclui ou arquiva. |

**Aliases legados temporários (`v1.0.0`):** `/v1/friend/persona` e `/v1/conversations/friend/ensure` passam a delegar internamente para o Pulse Principal (`is_primary=true`) com cabeçalho `Deprecation: true`, evitando quebra abrupta de integrações internas durante a migração.

**Eventos no SSE Global (`/v1/events/global`):**
- `pulse.status.changed` (`active`, `observing`, `reflecting`, `orchestrating`, `paused`, `quota_limited`)
- `pulse.initiative.created` / `pulse.initiative.updated` / `pulse.initiative.resolved`
- `pulse.objective.suggested` / `pulse.objective.updated`
