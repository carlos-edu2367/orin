# 05 — Discord 2.0 e Governança de Canais Proativos

## 1. Papel do Discord no Orin 1.0.0

Enquanto o **App Android (`.apk`)** oferece a experiência nativa Liquid Glass dedicada ao Pulse, o **Discord** permanece como canal universal de operação assíncrona tanto para quem roda o Orin no **Windows** quanto em **Servidor VPS** — atendendo simultaneamente:
- **Pulse (Principal e Extras):** entrega de descobertas, pedidos de aprovação, resumos diários e conversa direta por texto ou áudio.
- **Orin Code e Orin Chat:** acompanhamento de sessões de engenharia, decisões interativas (`AskUserQuestion`, aprovação de permissões e planos) e canais/threads vinculados a conversas ou projetos (`discord_channel_routes`).

---

## 2. Configuração Completa e Simplificada do Discord (Web + APK)

Hoje a configuração do Discord em `McpSection.tsx` / `discord_routes.py` exige copiar manualmente IDs numéricos de usuários e canais (`allowed_discord_user_ids_json`, `allowed_channel_ids_json`), gerando atrito desnecessário.

Na `v1.0.0`, o novo hub **`Settings → Channels & Mobile → Discord`** (e a tela equivalente no App Android) foi redesenhado para que **mesmo uma pessoa não-técnica crie ou conecte um bot em menos de 2 minutos**, em 3 cartões visuais ilustrados:

1. **Guia Ilustrado + Conexão Instantânea do Bot:**
   - Inclui guia visual passo a passo com botão direto para o Discord Portal para quem nunca criou um bot, além de campo único seguro para colar o `Bot Token` (cifrado via `ProviderSecretCipher`, nunca reexibido).
   - O backend valida imediatamente o token, descobre `application_id`, gera automaticamente o **Botão de 1 Clique *"Add Bot to My Server"*** (já com as permissões exatas calculadas) e verifica em tempo real se o `Message Content Intent` está ligado, mostrando uma ilustração exata de qual chave ativar caso falte.
2. **Seletor Visual de Servidores, Canais e Membros (Zero IDs Manuais):**
   - Novos endpoints `GET /v1/discord/guilds` e `GET /v1/discord/guilds/{guild_id}/channels` consultam os servidores onde o bot já entrou e permitem marcar canais e membros autorizados em dropdowns visuais com busca por nome (`#pulse-geral`, `#kinoby`, `@carlos`), mantendo suporte avançado opcional a IDs.
3. **Mapeamento Visual Multi-Pulse → Discord:**
   - Permite definir em segundos onde cada Pulse entrega suas iniciativas:
     - *Exemplo:* `Pulse Principal` → DM do usuário ou `#pulse-pessoal`; `Pulse KinoBy` → canal `#kinoby-launch`; `Pulse Infra` → `#alertas-vps`.
   - Suporta também vincular um **Bot Discord dedicado opcional por Pulse Extra**, caso o usuário queira identidades/avatares de bots separados no servidor Discord.

---

## 3. Experiência Interativa do Pulse no Discord

### 3.1 Cards Limpos de Iniciativa e Decisão
Evolução de `src/agentos/discord/formatter.py` e `discord_interaction_bindings` (adicionando os `action_kind` `'pulse_initiative_decision'` e `'pulse_objective_confirm'`):

- **Card de Proposta / Aprovação do Pulse:**
  - Cabeçalho com nome e identidade do Pulse (`Pulse · KinoBy`).
  - Resumo objetivo em 3–5 linhas + campo curto *Por que agora* + custo/branch isolada (quando aplicável).
  - Botões nativos Discord:
    - **`Aprovar`** (inicia ou aplica a próxima etapa autorizada)
    - **`Abrir / Discutir em Thread`** (cria uma thread Discord vinculada automaticamente àquela iniciativa!)
    - **`Adiar`**
    - **`Ignorar / Menos disso`** (registra sinal em `pulse_feedback_signals`)
- **Resumo Diário / Matinal Consolidado (`daily_digest`):**
  - Agrupa descobertas não-urgentes da madrugada/dia em um único embed enxuto com links rápidos por item, evitando spam de mensagens soltas.

### 3.2 Slash Commands Localizados (`en` Nativo + `pt-BR`) e Respostas Multilíngues
Os comandos em `src/agentos/discord/slash_commands.py` passam a ter **definições nativas em inglês (`en-US`)** com `name_localizations` e `description_localizations` oficiais para **`pt-BR`**, e os botões dos cards respeitam o `ui_locale` do perfil (`Approve` / `Aprovar`, `Snooze` / `Adiar`), enquanto **todo o conteúdo gerado pelo Pulse** (mensagens, títulos de propostas, resumos matinais e áudios TTS) é emitido no **`preferred_language` / `response_language` livre do usuário** (qualquer idioma):
- `/pulse status [slug]` — current state of your Pulses, tracked goals, and activity pace.
- `/pulse ask <message> [pulse]` — talk directly to your Primary Pulse or an Extra Pulse.
- `/pulse goal <objective> [project]` — declare a new active goal straight from Discord.
- `/pulse pause [duration]` / `/pulse resume` — pause or resume proactive checks in one command.
- `/code` e `/chat` — continuam abrindo ou vinculando sessões de Orin Code (no sandbox do perfil quando em VPS) e Orin Chat.

### 3.3 Mensagens de Voz e Áudio Bidirecional em Qualquer Idioma
- Mensagens de voz nativas enviadas pelo celular no Discord são transcritas automaticamente com **detecção multilíngue** (`audio_transcriber.py`, sem travar em `pt-BR`) e alimentam tanto a resposta conversacional quanto a extração opcional de objetivos sugeridos do Pulse.
- Opção configurável por Pulse: responder mensagens de voz do usuário com nota de áudio sintetizada (TTS multilíngue no idioma preferido daquele usuário/Pulse) anexada junto ao resumo em texto.

---

## 4. Orquestração Cross-Channel e Anti-Fadiga (`NotificationRouter`)

Com quatro superfícies ativas (**Web/Desktop**, **App Android APK**, **Discord** e **Toast do SO**), o Orin `1.0.0` introduz um roteador central `src/agentos/pulse/notification_router.py` para evitar notificações duplicadas ou invasivas:

1. **Regra de Presença Ativa (Grace Delay Inteligente):**
   - Se o usuário está com o Orin Web/Desktop aberto e ativo em primeiro plano (`presence_heartbeat` nos últimos 45s), descobertas normais aparecem primeiro de forma silenciosa na UI; o Push no celular/Discord aguarda um curto *grace period* caso já seja resolvido na tela aberta (iniciativas `immediate` furam a espera).
2. **Sincronização Instantânea de Resolução:**
   - Se o usuário aprova uma iniciativa pelo **botão da notificação Push no Android**, o backend marca `resolved_via = 'android'`, emite `pulse.initiative.resolved` no SSE Web e **edita automaticamente a mensagem correspondente no Discord** (desabilitando os botões e exibindo `"Aprovado via App Mobile às 08:14"`). O inverso vale quando aprovado pelo Discord ou pela Web.
3. **Horário de Silêncio Unificado (`quiet_hours`):**
   - Definido no perfil/Pulse e respeitado simultaneamente pelo motor de Push Android e pelo Discord Bridge: durante a janela de silêncio, qualquer item não-crítico é retido na fila de `daily_digest` para entrega consolidada no horário de despertar do usuário.
