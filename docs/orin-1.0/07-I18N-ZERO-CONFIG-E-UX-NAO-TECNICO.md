# 07 — Internacionalização (`EN` + `PT-BR`), Idioma Livre de Resposta e Experiência Zero-Config para Não-Técnicos

## 1. Mudança de Paradigma na `v1.0.0`

Até a `v0.14.2`, o Orin cresceu como uma ferramenta construída por e para engenheiros de software lusófonos:
- A interface misturava inglês (`General`, `Memory`, `Providers`) com português hardcoded (`Personagens`, `Leitura visual`, `Bancada`, `Cena`) sem camada de internacionalização;
- O sistema de voz e o antigo Orin Friend tinham instruções fixas em português no backend (`src/agentos/agentic/prompts.py`, `src/agentos/memory/friend_persona.py`, `src/agentos/pipelines/goal.py`, `src/agentos/discord/bridge_service.py`);
- O primeiro uso exigia entender conceitos técnicos como provedores de API, URLs de Ollama (`http://localhost:11434`), IDs de modelos, CLIs de terminal, tokens, worktrees e IDs numéricos do Discord.

Na **`v1.0.0`**, o Orin assume dois compromissos transversais em todas as superfícies (**Web, Desktop Windows, App Android `.apk`, Discord e Documentação Pública**):
1. **Global por padrão:** interfaces e READMEs escritos **nativamente em inglês (`en`)**, com **tradução completa em português (`pt-BR`)**, enquanto **a IA responde no idioma de preferência do usuário (qualquer idioma humano, sem limitação a inglês ou português)**.
2. **Útil e encantador para pessoas não-técnicas:** o máximo possível já vem pronto e pré-configurado de fábrica (*Out-of-the-Box*), com altíssimo padrão de UX/UI e zero jargão técnico obrigatório.

---

## 2. Arquitetura de Idiomas em Dois Eixos Independentes

O erro mais comum em softwares de IA é acoplar o idioma dos botões da tela ao idioma em que o modelo conversa. No Orin `1.0.0`, esses dois conceitos são **estritamente separados**:

```text
+-------------------------------------------------------------------------------------------------+
| EIXO 1: IDIOMA DA INTERFACE E READMES (ui_locale)                                               |
| - Escopo: Botoes, menus, configuracoes, toasts, onboarding, erros de UI e READMEs               |
| - Idioma Nativo / Fonte Canonica: English ("en")                                                |
| - Traducao Oficial Empacotada:    Portugues - Brasil ("pt-BR") com 100% de paridade em CI       |
+-------------------------------------------------------------------------------------------------+
                                         =/= (Desacoplado)
+-------------------------------------------------------------------------------------------------+
| EIXO 2: IDIOMA DE RESPOSTA DO ORIN (preferred_language / response_language)                     |
| - Escopo: Conversas (Pulse, Chat, Code), Voz ao Vivo (STT/TTS), Cards do Feed do Pulse,         |
|           Resumos Diarios (Digests), Objetivos sugeridos, Memorias sintetizadas e Discord       |
| - Valores Suportados: QUALQUER IDIOMA HUMANO (BCP-47 ou nome natural, ex.: "en", "pt-BR",       |
|   "es", "ja", "fr", "de", "it", "ko", "zh-CN", "ar", "hi", ...) + modo "auto"                   |
+-------------------------------------------------------------------------------------------------+
```

### 2.1 Eixo 1 — Interfaces e READMEs (`en` Nativo + `pt-BR`)

1. **Catálogos Tipados de Tradução:**
   - **Web / Desktop (`frontend/src/i18n/`):** catálogo canônico em `locales/en/*.json` (fonte da verdade de tipos TypeScript) + espelho `locales/pt-BR/*.json`. Carregamento síncrono sem *flash* de chaves cruas.
   - **App Android (`mobile/src/i18n/`):** mesma estrutura `en` (nativo) + `pt-BR`, detectando automaticamente o locale do Android (`expo-localization`) na primeira abertura, com troca instantânea em 1 toque.
   - **Desktop Electron (`desktop/electron/`):** menus de bandeja (tray), diálogos nativos e splash screen com dicionário `en` default + `pt-BR`.
   - **Discord Bot (`src/agentos/discord/`):** slash commands registrados usando os campos oficiais do Discord `name_localizations` e `description_localizations` (`en-US` padrão + `pt-BR`); rótulos de botões (`Approve` / `Aprovar`, `Snooze` / `Adiar`) seguem o `ui_locale` salvo no perfil do dono.
2. **Padrão Oficial de `README`s do Repositório:**
   - `README.md` na raiz do repositório passa a ser **100% nativo em inglês**, com barra seletora de idioma no topo apontando para `README.pt-BR.md`.
   - O mesmo padrão aplica-se a `docs/orin-1.0/README.md` + `docs/orin-1.0/README.pt-BR.md` e aos guias principais de usuário/servidor (`docs/SERVER.md` + `docs/SERVER.pt-BR.md`, `docs/LAUNCHER.md` + `docs/LAUNCHER.pt-BR.md`).
3. **Detecção Inteligente no Primeiro Acesso:**
   - Se o navegador/sistema operacional reportar `pt*` (`pt-BR`, `pt-PT`), `ui_locale` inicia em `pt-BR`; para qualquer outro idioma do sistema (`en`, `es`, `ja`, `de`, `fr`, etc.), `ui_locale` inicia no inglês nativo (`en`), permitindo alternar no canto superior direito já na tela de boas-vindas.
4. **Gate Automatizado na CI (`i18n-guard.test.ts`):**
   - Falha o build se qualquer chave presente em `en` estiver ausente ou vazia em `pt-BR` (ou vice-versa), se placeholders (`{{name}}`, `{{count}}`) divergirem, ou se novos componentes React/React Native introduzirem texto literal visível fora do helper `t(...)`.

### 2.2 Eixo 2 — Idioma de Resposta Universal (`preferred_language`)

Um usuário japonês, espanhol, alemão ou francês pode usar a interface do Orin em inglês (`ui_locale = "en"`) e configurar seu idioma preferido de conversa como **Japonês (`ja`)**, **Espanhol (`es`)**, **Alemão (`de`)** — ou um brasileiro pode usar a interface em inglês e querer que o Orin fale em **Português (`pt-BR`)**.

1. **Persistência e Hierarquia de Resolução:**
   - Nível Perfil (`users.preferred_language`, default inicial detectado do SO do usuário no onboarding — ex.: navegador em espanhol já pré-seleciona `Español (es)` como idioma de resposta mesmo com a UI em `English`!).
   - Nível Pulse (`pulse_instances.response_language`, nullable — quando `NULL`, herda `users.preferred_language`; permite, por exemplo, ter um Pulse Extra *"English Practice"* que só conversa em inglês enquanto o Pulse Principal fala espanhol ou português).
   - Modo `"auto"` (opção explícita *"Match my message language"*): responde sempre no idioma da última mensagem do usuário na conversa ativa e usa o idioma primário do perfil para iniciativas proativas em background.
   - **Atualização Conversacional Natural:** se o usuário disser ao Pulse por voz ou texto *"From now on, speak to me in French"*, o agente atualiza a preferência de idioma via tool dedicada (`set_language_preference`) sem obrigar o usuário a abrir configurações!
2. **Auditoria de Remoção de PT-BR Hardcoded no Backend (`src/agentos/`):**
   Todos os prompts internos do runtime passam a ser escritos em **inglês limpo e neutro**, injetando um bloco determinístico `<LanguagePolicy>` em **todo turno** (Chat, Code, Live Voice, Reflexão do Pulse, Títulos/Cards do Feed, `/goal` e Discord):

   | Arquivo Atual (`v0.14.2`) | Problema Atual | Correção na `v1.0.0` |
   | --- | --- | --- |
   | `src/agentos/agentic/prompts.py` (`LIVE_MODE_SPEAK_GUIDANCE`, `FRIEND_SYSTEM_PROMPT_SECTION`) | Força literalmente `"pt-BR nativo"` e `"em português do Brasil"` na fala `<speak>`. | Reescrito em inglês nativo (`PULSE_SYSTEM_PROMPT`, `LIVE_MODE_SPEAK_GUIDANCE`); o bloco `<speak>` instrui síntese natural no `effective_response_language` do usuário. |
   | `src/agentos/memory/friend_persona.py` (`compile_persona_rubric`, `FRIEND_REFLECTION_INSTRUCTION`) | Compila rubrica de personalidade e extração JSON fixas em PT-BR. | `src/agentos/pulse/persona.py` compila a rubrica canônica em inglês + diretriz explícita de idioma e gera notas/SOUL no `effective_response_language`. |
   | `src/agentos/live_voice/` (`providers.py`, `engines.py`, `session.py`) | Assume `pt-BR` por padrão em STT/TTS. | Passa código BCP-47 do `effective_response_language` (ou detecção multilíngue automática) ao motor STT e escolhe vozes TTS multilíngues capazes de pronunciar qualquer idioma com naturalidade. |
   | `src/agentos/pipelines/goal.py` (`GoalError`, `goal_evaluator.py`) | Mensagens de erro em PT-BR fixo e passos `"turno"`, `"avaliar"`, `"retomar"`. | Códigos estruturados traduzidos na UI (`en`/`pt-BR`) e avaliador emitindo justificativas no `effective_response_language`. |
   | `src/agentos/discord/bridge_service.py` & `formatter.py` | Prompt default de anexo e textos de embed fixos em PT-BR. | Chrome de UI localizado (`en`/`pt-BR`) e prompts/resumos gerados no `effective_response_language`. |

---

## 3. Foco em Pessoas Não-Técnicas: Filosofia "Já Vem Pronto" (*Zero-Config Out-of-the-Box*)

Para que uma pessoa não-técnica adote o Orin no dia a dia, **nenhuma tela principal pode parecer um painel de engenharia** e **nenhuma configuração manual evitável deve ser exigida do usuário**.

### 3.1 O que Já Vem Pronto sem Configurar Nada

| Necessidade do Usuário | Como Funcionava (`v0.14.2`) | Como Já Vem Pronto na `v1.0.0` |
| --- | --- | --- |
| **Escolher qual modelo usar** | Usuário precisava escolher provedor (`OpenRouter`, `Anthropic`, `OmniRoute`...) + ID técnico do modelo + nível de `effort`. | **`Orin Auto` ativado de fábrica:** um roteador inteligente escolhe sozinho o modelo rápido para conversas curtas, o modelo forte para análises profundas e o modelo visual para imagens/PDFs. |
| **Usar o Orin em Servidor / Família / Equipe** | Cada perfil precisava cadastrar suas próprias chaves de API e configurar modelos do zero. | **Shared Server AI Pool:** o administrador configura a IA uma única vez no servidor e ativa *"Share AI with invited profiles"*. Qualquer convidado entra e **usa Chat, Pulse, Voz e Pesquisa imediatamente com zero chaves de API**. |
| **Entrar no App Celular ou Web** | Digitar URL, usuário, senha provisória, trocar senha e achar configurações. | **Convite Mágico por Link / QR Code:** 1 clique no link ou 1 leitura da câmera no `.apk` já configura a URL do servidor, autentica o aparelho, ativa notificações Push e pergunta apenas nome e idioma preferido. |
| **Criar e configurar um Pulse** | Editar sliders técnicos, `SOUL.md` ou montar agendamentos cron do zero. | **Pulse Principal já nasce pronto + Galeria de Templates de 1 Clique** (*Personal Assistant*, *Study & Research*, *Business & Goals*, *Content Creator*, *Finance & Admin*, *Software Engineering*). |
| **Ler arquivos, pesquisar e gerar entregas** | Configurar skills, servidores MCP ou ferramentas manualmente. | **Capacidades Nativas Pré-Instaladas:** leitura de PDFs, Word, Excel/CSV, imagens, geração de relatórios/planilhas para download, lembretes/rotinas em linguagem natural e voz pronta para falar. |
| **Instalar no Windows** | Exigia familiaridade com modelos/CLIs no wizard. | `OrinSetup.exe` silencioso: detecta idioma, microfone e contas de IA já existentes, oferecendo conexão guiada de 1 clique para quem está começando do zero. |

### 3.2 Onboarding em 3 Passos (< 60 Segundos)

Substituição completa do `OnboardingWizard.tsx` atual por uma recepção Liquid Glass acolhedora, rápida e livre de termos técnicos:

1. **Passo 1 — Boas-Vindas & Seu Idioma (10s):**
   - Pílula discreta no canto superior: `UI: English | Português`.
   - Pergunta amigável: *"What should I call you?"* + seletor inteligente *"Preferred language for conversations & voice"* (pré-preenchido automaticamente pelo idioma do dispositivo do usuário — suportando qualquer idioma do mundo, ex.: *English*, *Português*, *Español*, *Français*, *日本語*, *Deutsch*...).
2. **Passo 2 — Conexão Instantânea de Inteligência (0s a 30s):**
   - **Pulada automaticamente (0 segundos!)** se: (a) o perfil estiver em um servidor com *Shared AI Pool* ativo, ou (b) o Orin local já detectar uma assinatura autenticada pronta para uso (com opção discreta *"Change connection"*).
   - Caso precise conectar pela primeira vez localmente: cartões visuais limpos (*"Sign in with an existing AI account"* ou *"Paste one API Key — OpenRouter / OpenAI / Anthropic / Gemini"* com botão direto que abre a página exata de criação da chave e configura todos os modelos padrão automaticamente ao colar). Opções avançadas como `Ollama URL` e `OmniRoute` ficam recolhidas em *"Local & Advanced Providers"*.
3. **Passo 3 — Conheça seu Pulse (20s):**
   - Escolha visual tátil do Avatar (Orbs Luminosos como *Aura* ou Mascotes como *Orin Glass*) com botão de ouvir a voz em tempo real no idioma escolhido.
   - Pergunta opcional de 1 toque (ou por voz): *"What would you like help with first?"* (chips humanos: *Organize my day & goals*, *Research & learn faster*, *Run a business or project*, *Create content*, *Build software*) → já inaugura o workspace com o primeiro objetivo vivo configurado!

---

## 4. Interface Adaptativa e Tradução de Jargão Técnico (*Human Vocabulary*)

### 4.1 Modo Simples Padrão vs. Modo Desenvolvedor (`experience_mode`)
O Orin `1.0.0` atende desde uma pessoa completamente leiga até um engenheiro sênior através de uma **interface adaptativa limpa**:

- **`Standard Mode` (Padrão para novos perfis sem repositórios/CLIs dev):**
  - Destaca **Pulse** (Feed, Objetivos, Voz), **Chat**, **Projects** (organizados como espaços de documentos, metas e conversas) e **6 Hubs simples de Configurações**.
  - Oculta da barra principal e dos menus primários elementos exclusivos de programação: badge `>_ Orin Code`, `Workbench / Diff / Terminal`, `Git Worktrees`, `Hooks`, `MCP stdio JSON` e `Keybindings JSON`.
- **`Developer Mode` (Ativado automaticamente se CLIs dev/projetos de código forem usados, ou com 1 clique em Settings / atalho):**
  - Mantém exatamente a estética minimalista Liquid Glass, mas exibe a criação direta de sessões **Orin Code**, a **Bancada (`Workbench`)**, inspeção de diffs/worktrees nas iniciativas técnicas do Pulse e as seções avançadas de engenharia nos Hubs de Configuração.

### 4.2 Tabela de Vocabulário Humano Obrigatório na UI

| Conceito Interno | Proibido Mostrar na UI Padrão | Como Mostrar (`en` Canônico / `pt-BR`) |
| --- | --- | --- |
| Roteamento padrão de modelo | `provider + model_id + effort` | **Auto (Smart)** / **Automático (Inteligente)** |
| Arquivo `SOUL.md` e vetor de traits | `Sync SOUL.md` / `Trait Vector` | **Personality & Tone** / **Personalidade e Tom** *(edição Markdown apenas em "Advanced")* |
| Orçamento `daily_token_budget` | `250,000 tokens/day` | **Activity Pace: Light · Balanced · Intensive** / **Ritmo: Leve · Equilibrado · Intenso** |
| Expressão `cron` de agendamento | `0 9 * * 1-5` | **Every weekday at 9:00 AM** / **Dias úteis às 09:00** *(ou criar falando com o Pulse)* |
| Servidores MCP e Skills | `Configure MCP stdio / YAML` | **Capabilities & Connections** / **Capacidades e Conexões** *(galeria de 1 clique)* |
| Níveis de Autonomia `0..4` | `Autonomy Level 2 (read_only)` | **Ask First · Suggest & Research · Prepare Drafts · Act Within Limits** |
| Erros de rede / cota / provedor | `HTTP 429 RateLimitError: quota...` | **AI limit reached for now — trying backup model / Pause until 14:00** *(com botão de 1 clique)* |

---

## 5. Padrão de Excelência de UX/UI (Consumer Quality Gates)

Nenhuma tela do Orin `1.0.0` é considerada pronta sem cumprir os seguintes critérios de acabamento:

1. **Regra dos 3 Segundos:** qualquer pessoa não-técnica olhando para uma tela pela primeira vez deve entender em menos de 3 segundos (a) o que está acontecendo e (b) qual é a ação principal disponível.
2. **Zero Estados Vazios Frios (*Warm Empty States*):** uma tela vazia de Pulse, Projetos ou Objetivos nunca mostra `"No records found"`; mostra o `<PulseAvatar />` vivo com 3 sugestões clicáveis reais no idioma do usuário.
3. **Zero Erros Técnicos Crus:** falhas de conexão, microfone sem permissão ou chave expirada exibem explicação humana curta + botão direto de resolução (*"Test Connection Again"*, *"Switch to Auto"*, *"Check Microphone"*).
4. **Consistência Cross-Platform (Web, Desktop e Android `.apk`):** mesmas metáforas visuais Liquid Glass, mesmos nomes em `en` e `pt-BR`, mesma resposta háptica/animada a 60/120fps e respeito total a `prefers-reduced-motion` e navegação por teclado/leitores de tela.
