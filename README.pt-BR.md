<div align="center">

[English](./README.md) | **Português (BR)**

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/banner-pt-br-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/banner-pt-br-light.svg">
  <img alt="Orin v1.0.0 — Companheiro de IA Proativo, Workspace Liquid Glass e Bancada de Engenharia com Sandbox" src="docs/images/readme/banner-pt-br-dark.svg" width="100%">
</picture>

<br/>

**Seu companheiro de IA proativo, workspace limpo e bancada de engenharia com sandbox — rodando com privacidade no seu computador, no seu servidor Linux e no seu celular Android.**

<br/>

[![Release](https://img.shields.io/github/v/release/carlos-edu2367/orin?style=for-the-badge&color=B4A4EF&logo=github&logoColor=white&label=release)](https://github.com/carlos-edu2367/orin/releases/latest)
[![Arquitetura](https://img.shields.io/badge/arquitetura-Local--First%20%2B%20VPS-10b981?style=for-the-badge&logo=sqlite&logoColor=white)](#arquitetura-e-segurança)
[![Plataformas](https://img.shields.io/badge/plataformas-Windows%20%C2%B7%20Linux%20%C2%B7%20Android-6366f1?style=for-the-badge)](#início-rápido-zero-config)
[![Idiomas](https://img.shields.io/badge/UI-EN%20%2B%20PT--BR%20%7C%20IA%20Qualquer%20Idioma-0ea5e9?style=for-the-badge)](#arquitetura-de-idiomas)
[![License: MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-64748b?style=for-the-badge)](LICENSE)

<br/>

[**O que é o Orin**](#o-que-é-o-orin-100) ·
[**Início Rápido**](#início-rápido-zero-config) ·
[**App Android**](#orin-pulse-para-android-apk) ·
[**Discord 2.0**](#discord-20) ·
[**Orin Code & Provedores**](#para-desenvolvedores-e-usuários-avançados) ·
[**Segurança e Isolamento**](#arquitetura-e-segurança) ·
[**Desenvolvimento**](#desenvolvimento-local)

<br/>

<table>
  <tr>
    <td align="center" width="50%">
      <a href="https://github.com/carlos-edu2367/orin/releases/latest/download/OrinSetup.exe">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-windows-pt-br-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-windows-pt-br-light.svg">
          <img alt="Baixar para Windows (OrinSetup.exe)" src="docs/images/readme/download-windows-pt-br-dark.svg" width="100%">
        </picture>
      </a>
    </td>
    <td align="center" width="50%">
      <a href="#servidor-linux-vps-auto-hospedado-1-comando">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-linux-pt-br-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-linux-pt-br-light.svg">
          <img alt="Linux Desktop e Servidor VPS Auto-Hospedado" src="docs/images/readme/download-linux-pt-br-dark.svg" width="100%">
        </picture>
      </a>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <a href="#orin-pulse-para-android-apk">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-android-pt-br-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-android-pt-br-light.svg">
          <img alt="Baixar Orin Pulse para Android (APK Assinado)" src="docs/images/readme/download-android-pt-br-dark.svg" width="100%">
        </picture>
      </a>
    </td>
    <td align="center" width="50%">
      <a href="#orin-code-e-pipelines">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-cli-pt-br-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-cli-pt-br-light.svg">
          <img alt="Orin Code CLI & SDK" src="docs/images/readme/download-cli-pt-br-dark.svg" width="100%">
        </picture>
      </a>
    </td>
  </tr>
</table>

</div>

---

## O que é o Orin 1.0.0?

**Orin** é um workspace pessoal de IA privado e auto-hospedável, desenhado para funcionar sem atrito desde o primeiro minuto — seja para organizar metas do dia a dia, gerenciar um negócio, estudar ou entregar software em produção.

Com a nova interface **Orin Liquid Glass**, o Orin reúne três experiências integradas sobre o mesmo motor durável:

| Experiência | Feita para | O que entrega |
| :--- | :--- | :--- |
| **Pulse** | Todos | Seu companheiro de IA proativo. O Pulse lembra dos seus objetivos, acompanha o que importa enquanto você está longe, prepara resumos ou rascunhos úteis e pede sua aprovação antes de agir. Execute **1 Pulse Principal** mais **Pulses Especialistas** (para trabalho, estudos, pesquisa ou projetos), cada um com avatar modular inspirado em Dots, voz, ritmo e nível de autonomia próprios (`0` a `4`). |
| **Orin Chat** | Todos | Um espaço de conversa limpo e direto que lê documentos e planilhas, pesquisa na web, gera mídia, executa rotinas agendadas em linguagem natural e coordena agentes especialistas quando uma tarefa fica complexa. |
| **Orin Code** | Desenvolvedores | Bancada completa de engenharia ao lado do chat: prévia ao vivo, arquivos e diffs, terminal, checkpoints SHA-256 na **Máquina do Tempo**, Git worktrees, pipelines declarativos em YAML e compatibilidade com o `claude-agent-sdk` — nativamente no desktop ou com sandbox isolado por perfil em VPS Linux. |

### Projetado Primeiro para Pessoas Não-Técnicas

O Orin `1.0.0` elimina o atrito técnico que normalmente prende IAs auto-hospedadas a comandos de terminal e documentação de API:

- **Onboarding em menos de 60 segundos:** escolha o idioma da interface e o idioma das conversas, conecte uma assinatura de IA existente ou cole uma única API key (ou pule essa etapa completamente ao entrar em um servidor com **Shared AI Pool**), escolha um avatar para o Pulse e comece.
- **Roteamento inteligente `Orin Auto`:** você não precisa decorar IDs de modelos nem comparar preços por token. O `Orin Auto` escolhe automaticamente o melhor modelo disponível para conversa rápida, raciocínio profundo, voz ou código, com troca automática se algum provedor atingir o limite de uso.
- **Interface adaptativa (`Modo Padrão` vs. `Modo Desenvolvedor`):** pessoas no uso cotidiano veem linguagem humana clara (*Ritmo de Atividade*, *Personalidade e Tom*, *Capacidades e Conexões*, *Perguntar Antes / Preparar Rascunhos*) em 6 hubs unificados de Configurações, sem jargões como `cron`, `MCP stdio` ou `Git worktrees`. Desenvolvedores recebem a bancada completa do **Orin Code** e controles avançados automaticamente ao abrir um projeto de código ou ativar o **Modo Desenvolvedor** em 1 clique.

---

## Arquitetura de Idiomas

O Orin `1.0.0` separa estritamente **o idioma dos botões da tela** do **idioma em que o Orin conversa e fala com você**:

| Eixo | Escopo | Idiomas Suportados |
| :--- | :--- | :--- |
| **Interface e Documentação (`ui_locale`)** | Menus, botões, onboarding, configurações, slash commands do Discord, bandeja Electron, app Android e READMEs do repositório | **Inglês nativo (`en`)** + tradução completa em **Português do Brasil (`pt-BR`)** (100% de paridade de chaves validada na CI) |
| **Idioma de Resposta e Voz (`response_language`)** | Cards do Feed do Pulse, resumos diários, Chat, Orin Code, respostas no Discord e Voz ao Vivo full-duplex (STT + TTS) | **Qualquer idioma humano** (Português, Inglês, Espanhol, Japonês, Francês, Alemão, Coreano, Mandarim, Árabe, Hindi e outros) — ou `auto` para acompanhar cada mensagem dinamicamente |

---

## Início Rápido (Zero-Config)

### Windows Desktop

Baixe e execute o **[OrinSetup.exe](https://github.com/carlos-edu2367/orin/releases/latest/download/OrinSetup.exe)**. Ele instala no seu usuário (sem precisar de administrador), verifica o checksum SHA-256 e a assinatura Ed25519, cria atalhos na Área de Trabalho e no Menu Iniciar, adiciona `orin` e `orin-code` ao `PATH` e abre o Orin direto.

> [!NOTE]
> Sem certificado EV, o Windows SmartScreen pode exibir um aviso na primeira execução: clique em **Mais informações -> Executar assim mesmo**. Todos os pacotes oficiais de release são assinados com Ed25519 e verificados contra a chave pública pinada antes da ativação.

```powershell
# Instalação em uma linha (PowerShell)
irm https://github.com/carlos-edu2367/orin/releases/latest/download/install.ps1 | iex

# Instalação silenciosa / automação
OrinSetup.exe --silent [--dir C:\Orin] [--to 1.0.0] [--no-shortcut] [--no-path]
```

### Linux Desktop (Ubuntu / Debian x64)

```bash
curl -fsSL https://github.com/carlos-edu2367/orin/releases/latest/download/install.sh | bash
```

Instala no seu usuário em `~/.local/share/Orin/versions` e `~/.local/bin/orin` sem `sudo`, verifica checksums e assinaturas, faz auto-teste do binário preparado antes de promover `current` e cria o atalho no menu de aplicativos.

### Servidor Linux VPS Auto-Hospedado (1 Comando)

Execute o Orin 24/7 na sua própria VPS Ubuntu 22.04/24.04+ ou Debian 12+ (`x86_64` ou `arm64`) para que o **Pulse** trabalhe em segundo plano e se conecte ao navegador, ao Discord e ao seu celular Android:

```bash
curl -fsSL https://orin.sh/install-server.sh | sudo bash -s -- --domain orin.example.com
```

O que o instalador configura automaticamente:

1. Instala o runtime leve e unificado **`orin serve`** (processo único `combined` por padrão, sem exigir Redis, PostgreSQL ou daemon Docker separado), configura o sandbox por perfil com `bubblewrap` e ativa HTTPS automático via **Caddy**.
2. Gera uma chave mestra de 256 bits (`0600`, exclusiva do usuário de sistema `orin-daemon`), registra serviços `systemd` e backups agendados, e exibe um link único de setup + QR Code no terminal para `/setup`.
3. **Shared AI Pool + Convites Mágicos para Família e Equipes:** configure um ou mais provedores de IA como **Shared AI Pool** com teto opcional de uso diário justo, depois clique em **Convidar Pessoa** (ou rode `orin invite create`) para compartilhar um **Link ou QR Code de Convite Mágico** de uso único. A pessoa convidada escaneia o QR ou abre o link, escolhe seu nome, idioma e senha, e já entra com `Orin Auto`, Pulse e Voz ao Vivo funcionando — sem nunca precisar lidar com API keys.

#### Docker Compose, Coolify e Cloud-Init

Templates prontos para deploy vivem em `deploy/`:

- **Docker Compose + HTTPS automático via Caddy:** `deploy/docker-compose.yml`, `deploy/Dockerfile.server` e `deploy/Caddyfile`
- **Template 1-Click para Coolify:** `deploy/coolify-template.json`
- **Cloud-Init (Hetzner, DigitalOcean, AWS, Oracle Cloud):** `deploy/cloud-init.yaml`

Consulte **[`docs/SERVER.md`](docs/SERVER.md)** para o guia completo de instalação em servidor, operação, variáveis de ambiente e configuração de sandbox.

---

## Orin Pulse para Android (`.apk`)

Leve seus Pulses no bolso com o aplicativo nativo **Orin Pulse** para Android (construído com React Native Expo Prebuild e `@shopify/react-native-skia`).

Baixe o `.apk` assinado em [GitHub Releases](https://github.com/carlos-edu2367/orin/releases/latest):
- **`orin-pulse-v1.0.0-arm64-v8a.apk`** — recomendado para celulares Android 64-bit modernos (download menor).
- **`orin-pulse-v1.0.0-universal.apk`** — compatível com todas as ABIs Android.

Cada `.apk` é assinado com Android APK Signature Scheme v2/v3/v4 (validado por `apksigner` na CI) e acompanhado de sua assinatura Ed25519 correspondente (`.apk.sig`).

### Destaques

- **Onboarding Zero-Config em 1 QR Scan:** escaneie um **QR de Pareamento (`orin://pair`)** da sua sessão web autenticada ou um **QR de Convite Mágico (`orin://invite`)** do administrador do servidor para criar sua conta e parear o aparelho atomicamente em um passo. Login direto por URL do servidor + usuário/senha ou API key com escopos também é suportado.
- **Troca Multi-Servidor e Multi-Perfil:** conecte-se simultaneamente ao seu servidor pessoal e à VPS da equipe. Cada conta fica isolada criptograficamente no Android Keystore e em storage MMKV namespaced, com troca instantânea no `AccountSwitcherSheet`.
- **Liquid Glass e Avatares Skia a 60/120fps:** superfícies translúcidas em SkSL Liquid Glass, Pulse Chat limpo inspirado em Dots, cards hápticos de aprovação no Pulse Feed e avatares modulares em Skia (*Aura*, *Prism*, *Solar*, *Nebula*, *Monolith*, *Orin Glass*, *Orin Soft 3D*, *Spark Spirit*, *Pixel Companion*).
- **Voz ao Vivo Full-Duplex:** palco de voz multilíngue em tempo real, com interrupção natural (*barge-in*), suporte a áudio Bluetooth e animação fluida do avatar.
- **Notificações Push Zero-Knowledge em Modo Duplo:**
  - **Modo Relay (`ORIN_PUSH_RELAY_URL`):** seu servidor Orin envia apenas um envelope opaco de despertar (`server_id_hash`, `event_id`, `urgency`) — zero texto de mensagem, títulos ou conteúdo privado jamais passam pelo relay. O celular desperta e busca a notificação diretamente no seu servidor via HTTPS.
  - **Modo Livre de Google:** funciona totalmente sem Google Play Services via **Stream SSE Direto** (`/v1/events/mobile-stream`) ou **UnifiedPush** (`ntfy`, NextPush, Sunup).

---

## Discord 2.0

Conecte seus Pulses ao Discord em menos de um minuto, sem copiar IDs numéricos de desenvolvedor nem editar arquivos de configuração:

- **Assistente Visual de 3 Cartões:** cole o token do bot, clique no link de **Convite do Bot em 1 Clique** com permissões mínimas pré-preenchidas e escolha canais e membros em um seletor visual ao vivo.
- **Roteamento Multi-Pulse por Canal:** direcione seu Pulse Principal e seus Pulses Especialistas para canais, threads ou DMs específicos.
- **Cards Interativos de Iniciativas e Comandos Localizados:** aprove, adie ou descarte propostas do Pulse direto nos botões do Discord. Os slash commands registram localizações nativas `en-US` e `pt-BR`, enquanto o Pulse responde no seu idioma de conversa preferido.
- **Respostas Opcionais em Voz / TTS:** envie áudios e receba respostas faladas opcionais direto no Discord.
- **`NotificationRouter` Cross-Channel:** aprovar ou descartar uma iniciativa na Web, no Desktop, no Android ou no Discord sincroniza instantaneamente nos demais canais sem alertas duplicados.

---

## Para Desenvolvedores e Usuários Avançados

### Modelos, Assinaturas e Provedores

O Orin é agnóstico de provedor. Combine assinaturas que você já paga, chaves de API e modelos locais offline com fallback automático e seleção de modelo por agente:

| Categoria | Provedores Suportados | Observações |
| :--- | :--- | :--- |
| **Assinaturas via CLI** | **Anthropic Claude Code (`claude`)**, **OpenAI Codex (`codex`)**, **Google Antigravity (`agy`)** | Usa sua assinatura atual com anéis de cota de 5 h e semanal em tempo real. As ferramentas nativas de cada CLI ficam desligadas; toda chamada passa pelo servidor MCP do Orin com checagem de permissões. |
| **APIs em Nuvem** | **OpenAI**, **Anthropic**, **Google Gemini**, **OpenRouter**, **NVIDIA NIM**, **OpenCode Zen** | Configuração com uma chave, controle de custos e roteamento automático `Orin Auto` para texto, visão, raciocínio, áudio e mídia. |
| **Local e Auto-Hospedado** | **Ollama** (local e cloud), **OpenCode** (`opencode serve`), **OmniRoute** | Inferência 100% offline e embeddings locais para busca semântica, além de roteamento com failover local opcional via OmniRoute. |

### Orin Code e Pipelines

Trabalhe direto no seu repositório Git usando o Split Workbench (prévia ao vivo, árvore de arquivos, diffs, terminal, checkpoints SHA-256 na **Máquina do Tempo**) ou no terminal:

```bash
orin code "Refatore o middleware de autenticação e adicione testes unitários"

# Automação headless (-p) em text, json ou stream-json
orin code -p "Rode a suíte de testes e resuma as falhas" --output-format text

# Continuar (-c), retomar (-r) ou rodar em segundo plano (--bg)
orin code -c -p "Corrija o caso de borda encontrado no relatório"
orin code -p "Execute a migração completa" --bg
```

- **Compatibilidade com `claude-agent-sdk`:** protocolo bidirecional `stream-json` (`initialize`, `can_use_tool`, `hook_callback`, `mcp_message`, `interrupt`, `rewind_files`, `set_model`, `set_permission_mode`) — aponte o `claude-agent-sdk` para `cli_path="orin-code"`.
- **Pipelines Declarativos em YAML e `/goal`:** fluxos multiagente com `map` em paralelo, gates de comando/esquema/verificador, orçamentos rígidos de tokens/custo/tempo e retomada pelo diário durável (veja [`docs/PIPELINES.md`](docs/PIPELINES.md)).
- **33 Eventos de Hooks e Memória no Workspace:** suporte a `ORIN.md`, `CLAUDE.md`, `.orin/rules/*.md`, `.claude/rules/*.md`, servidores MCP (OAuth 2.1 PKCE e stdio), Skills, Plugins e diagnósticos LSP.
- **Modos de Permissão e Automação de Navegador:** seis modos granulares de permissão (`default`, `acceptEdits`, `plan`, `auto`, `dontAsk`, `bypassPermissions`) além de automação de navegador via **Playwright MCP** (`@playwright/mcp`) com *handoff* humano (veja [`docs/ORIN_CODE.md`](docs/ORIN_CODE.md) e [`docs/MCP.md`](docs/MCP.md)).

<details>
<summary><b>Principais comandos da CLI <code>orin</code></b></summary>

```bash
orin                                        # Inicia o Orin local e abre a interface web
orin --desktop                              # Abre na janela nativa Desktop Electron
orin --desktop --background                 # Inicia minimizado na bandeja do sistema
orin status | logs --follow | restart | stop
orin autostart on|off|status                # Inicia em segundo plano ao fazer login
orin update [--check|--to VER|--rollback]   # Atualizações verificadas por Ed25519 + SHA-256
orin serve [--local-voice|--multiprocess]   # Runtime unificado de servidor multiperfil
orin server init|status|doctor|backup       # Provisionamento VPS, saúde e backups SQLite
orin invite create|list|revoke              # Links de Convite Mágico e QR Code no terminal
orin token create|list|revoke               # Personal Access Tokens com escopo (orin_pat_...)
orin user create|list|reset-password|disable|enable|quota
orin code [prompt]                          # Sessão Orin Code no terminal
orin pipeline list|status|resume|cancel     # Gerenciamento de pipelines declarativos
orin doctor                                 # Coleta pacote de diagnóstico redigido
orin db compact [--prune-days N]            # Checkpoint WAL, VACUUM e checagem de integridade
orin --uninstall                            # Remove a instalação e o runtime local
```

</details>

---

## Arquitetura e Segurança

O Orin `1.0.0` foi projetado com defesa em profundidade tanto para computadores pessoais quanto para servidores multiperfil expostos na internet:

```mermaid
flowchart LR
  subgraph Surfaces["Superfícies de Acesso"]
    Web["Web / Desktop Electron"]
    Android["Orin Pulse Android (.apk)"]
    Discord["Discord 2.0 Bot"]
    CLI["orin code CLI / SDK"]
  end

  subgraph Core["Núcleo Orin (Local ou VPS Linux)"]
    API["Gateway FastAPI + Auth"]
    Pulse["Motor Pulse + Orin Auto"]
    Store["SQLite WAL + Segredos HKDF"]
    Sandbox["Sandbox por Perfil (bwrap / podman)"]
  end

  Web & Android & Discord & CLI --> API
  API --> Pulse
  API --> Store
  Pulse --> Sandbox
```

- **Sandbox Linux por Perfil (`ProfileSandboxManager`):** em modo servidor, comandos shell, CLIs de código (`claude`, `codex`, `agy`), servidores `mcp_stdio`, hooks e verificadores de projeto rodam dentro de um sandbox isolado por perfil usando **`bwrap` (Bubblewrap)** ou **`podman` rootless** opcional, com limites de memória/CPU/PID via **`cgroups v2`** e isolamento de rede em user-mode (**`pasta` / `slirp4netns`**) bloqueando loopback do host, faixas LAN privadas RFC1918 e metadados de nuvem (`169.254.169.254`). A inicialização executa um auto-teste fail-closed obrigatório do sandbox.
- **Isolamento Criptográfico de Segredos por Perfil:** chaves de API de provedores, tokens OAuth e credenciais de push são cifrados em repouso com `ProviderSecretCipher` usando **chaves HKDF derivadas por perfil** (`user_id`), *write-only* na API e redigidos automaticamente dos logs.
- **Particionamento Zero-Leak Entre Perfis:** todas as tabelas de domínio e diretórios em disco (`<data>/users/<user_id>/`) pertencem estritamente ao dono. Tentativas de acesso a recursos de outro perfil retornam invariavelmente `404 Not Found` (validado continuamente por `tests/integration/api/test_profile_isolation.py`).
- **Taint Propagation e Permissões Fail-Closed:** entradas externas (buscas web, repositórios não confiáveis, mensagens recebidas) recebem marcação de contaminação (*taint*), impedindo que o Pulse execute ações privilegiadas automaticamente a partir de prompt injection. Comandos shell passam por parser AST via `tree-sitter` (fail-closed em sintaxe ambígua ou caminhos sensíveis como `.git/`, `.orin/`, `.env*`), e o Workspace Trust controla hooks e configurações MCP vindos de repositórios.
- **Autenticação Endurecida e Releases Assinadas:** senhas com Argon2id, verificação em tempo constante, rate limit progressivo contra força bruta, Device Sessions com rotação de refresh token e revogação por replay, Personal Access Tokens com escopos granulares (`pulse:read`, `pulse:interact`, `pulse:approve`, `code:full`, `admin`), stream tickets efêmeros de 30 segundos para SSE/WebSockets e verificação fail-closed de assinatura Ed25519 em todas as releases oficiais.

---

## Desenvolvimento Local

Requisitos: **Python 3.13+**, **[uv](https://docs.astral.sh/uv/)** e **Node.js 22+**.

```bash
# 1. Instalar dependências do backend e do frontend
uv sync --frozen --all-groups
npm --prefix frontend ci && npm --prefix frontend run build

# 2. Executar o Orin a partir do código-fonte
uv run orin

# Opcional: shims editáveis da CLI (`orin` e `orin-code`) e hot reload do Vite
uv tool install --editable .
npm --prefix frontend run dev -- --host 127.0.0.1
```

### Suíte de Validação

```bash
# Testes unitários do backend, isolamento de perfil, baseline de lint e head linear Alembic
uv run pytest -q tests/unit
uv run pytest -q tests/integration/api/test_profile_isolation.py
uv run python scripts/check_ruff_baseline.py
uv run alembic heads

# Typecheck, lint, build e unitários do frontend (inclui design-guard e i18n-guard)
cd frontend && npm run typecheck && npm run lint && npm run build && npx vitest run

# Shell Desktop Electron
node --check desktop/electron/main.cjs && cd desktop && npm test

# Workspace Mobile Android (mobile/)
cd mobile && npm ci && npm run typecheck && npm run lint && npm test
```

> [!TIP]
> No **Node 26**, o `localStorage` experimental nativo do Node entra em conflito com os testes jsdom do Vitest. Rode os testes do frontend com `NODE_OPTIONS=--no-experimental-webstorage`.

---

## Documentação

| Guia | Conteúdo |
| :--- | :--- |
| [`docs/releases/1.0.0.md`](docs/releases/1.0.0.md) | Notas oficiais da versão Orin `v1.0.0`, guia de atualização e verificação Ed25519 |
| [`docs/orin-1.0/README.pt-BR.md`](docs/orin-1.0/README.pt-BR.md) | Visão completa de produto e índice de especificações do Orin `1.0.0` ([English](docs/orin-1.0/README.md)) |
| [`docs/SERVER.md`](docs/SERVER.md) | Servidor Linux VPS auto-hospedado, `orin serve`, `orin server`, sandbox, Shared AI Pool e push |
| [`docs/LAUNCHER.md`](docs/LAUNCHER.md) | Launcher local e Desktop, modo bandeja, subcomandos CLI e auto-update com Ed25519 |
| [`docs/ORIN_CODE.md`](docs/ORIN_CODE.md) | Bancada Orin Code, CLI, permissões, hooks, agentes e configurações |
| [`docs/PIPELINES.md`](docs/PIPELINES.md) | Pipelines declarativos em YAML, gates, orçamentos, retomada e `/goal` |
| [`docs/MCP.md`](docs/MCP.md) | Conectores MCP, lazy loading, OAuth 2.1 PKCE e `mcp serve` |
| [`docs/PLUGINS.md`](docs/PLUGINS.md) | Plugins, hooks, diagnósticos LSP e marketplaces |
| [`docs/CREATING_SKILLS.md`](docs/CREATING_SKILLS.md) | Criação de Skills personalizadas |
| [`docs/RETRIEVAL.md`](docs/RETRIEVAL.md) | Busca semântica local e embeddings |
| [`docs/OMNIROUTE.md`](docs/OMNIROUTE.md) | Roteamento com failover entre contas usando OmniRoute |
| [`VISAO_GERAL.md`](VISAO_GERAL.md) / [`DESIGN.md`](DESIGN.md) | Visão geral do produto e sistema de design |

---

<div align="center">

Distribuído sob a [Licença MIT](LICENSE).

</div>
