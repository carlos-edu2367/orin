<div align="center">

**English** | [Português (BR)](./README.pt-BR.md)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/banner-light.svg">
  <img alt="Orin v1.0.0 — Proactive AI Companion, Liquid Glass Workspace, and Sandboxed Engineering Bench" src="docs/images/readme/banner-dark.svg" width="100%">
</picture>

<br/>

**Your proactive AI companion, calm workspace, and sandboxed engineering bench — running privately on your computer, your own Linux server, and your Android phone.**

<br/>

[![Release](https://img.shields.io/github/v/release/carlos-edu2367/orin?style=for-the-badge&color=B4A4EF&logo=github&logoColor=white&label=release)](https://github.com/carlos-edu2367/orin/releases/latest)
[![Architecture](https://img.shields.io/badge/architecture-Local--First%20%2B%20VPS-10b981?style=for-the-badge&logo=sqlite&logoColor=white)](#architecture-and-security)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%C2%B7%20Linux%20%C2%B7%20Android-6366f1?style=for-the-badge)](#quick-start-zero-config)
[![Languages](https://img.shields.io/badge/UI-EN%20%2B%20PT--BR%20%7C%20AI%20Any%20Language-0ea5e9?style=for-the-badge)](#language-architecture)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=for-the-badge)](LICENSE)

<br/>

[**What is Orin**](#what-is-orin-100) ·
[**Quick Start**](#quick-start-zero-config) ·
[**Android App**](#orin-pulse-for-android-apk) ·
[**Discord 2.0**](#discord-20) ·
[**Orin Code & Providers**](#for-developers-and-power-users) ·
[**Security & Isolation**](#architecture-and-security) ·
[**Development**](#local-development)

<br/>

<table>
  <tr>
    <td align="center" width="50%">
      <a href="https://github.com/carlos-edu2367/orin/releases/latest/download/OrinSetup.exe">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-windows-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-windows-light.svg">
          <img alt="Download for Windows (OrinSetup.exe)" src="docs/images/readme/download-windows-dark.svg" width="100%">
        </picture>
      </a>
    </td>
    <td align="center" width="50%">
      <a href="#self-hosted-linux-vps-one-command">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-linux-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-linux-light.svg">
          <img alt="Linux Desktop and Self-Hosted VPS" src="docs/images/readme/download-linux-dark.svg" width="100%">
        </picture>
      </a>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <a href="#orin-pulse-for-android-apk">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-android-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-android-light.svg">
          <img alt="Download Orin Pulse for Android (Signed APK)" src="docs/images/readme/download-android-dark.svg" width="100%">
        </picture>
      </a>
    </td>
    <td align="center" width="50%">
      <a href="#orin-code-and-pipelines">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/download-cli-dark.svg">
          <source media="(prefers-color-scheme: light)" srcset="docs/images/readme/download-cli-light.svg">
          <img alt="Orin Code CLI & SDK" src="docs/images/readme/download-cli-dark.svg" width="100%">
        </picture>
      </a>
    </td>
  </tr>
</table>

</div>

---

## What is Orin 1.0.0?

**Orin** is a private, self-hosted personal AI workspace built to feel effortless from the very first minute — whether you are organizing daily goals, running a business, studying, or shipping production software.

Wrapped in the **Orin Liquid Glass** interface, Orin brings three cohesive experiences together on one durable core:

| Experience | Built for | What it does |
| :--- | :--- | :--- |
| **Pulse** | Everyone | Your proactive AI companion. Pulse remembers your goals, watches what matters while you are away, prepares helpful briefs or drafts, and asks for your approval before acting. Run **1 Primary Pulse** plus **Specialist Pulses** (for work, study, research, or projects), each with its own modular Dots-inspired avatar, voice, pace, and autonomy level (`0` to `4`). |
| **Orin Chat** | Everyone | A calm, clutter-free conversation space that reads documents and spreadsheets, searches the web, generates media, runs scheduled routines in plain language, and coordinates specialist agents when a task gets complex. |
| **Orin Code** | Developers | A full engineering workbench beside the chat: live preview, files and diffs, terminal, SHA-256 **Time Machine** checkpoints, Git worktrees, declarative YAML pipelines, and `claude-agent-sdk` CLI compatibility — natively on desktop or safely sandboxed per profile on a Linux VPS. |

### Designed for Non-Technical People First

Orin `1.0.0` removes the setup friction that usually locks self-hosted AI behind terminal commands and API documentation:

- **Under-60-second onboarding:** Choose your interface language and conversation language, connect an existing AI subscription or paste a single API key (or skip that step entirely when joining a server with a **Shared AI Pool**), pick a Pulse avatar, and start.
- **`Orin Auto` smart routing:** You do not need to memorize model IDs or compare token prices. `Orin Auto` automatically chooses the right available model for quick chat, deep reasoning, voice, or coding, with automatic fallback if a provider hits a rate limit.
- **Adaptive interface (`Standard Mode` vs. `Developer Mode`):** Everyday users see clean, human language (*Activity Pace*, *Personality & Tone*, *Capabilities & Connections*, *Ask First / Prepare Drafts*) across 6 unified Settings hubs instead of technical jargon like `cron`, `MCP stdio`, or `Git worktrees`. Developers get the full **Orin Code** workbench and engineering controls automatically when opening a code project or toggling **Developer Mode** in one click.

---

## Language Architecture

Orin `1.0.0` strictly separates **what language the buttons are written in** from **what language Orin speaks and writes with you**:

| Axis | Scope | Supported Languages |
| :--- | :--- | :--- |
| **Interface & Documentation (`ui_locale`)** | Menus, buttons, onboarding, settings, Discord slash commands, Electron tray, Android app, and repository READMEs | **Native English (`en`)** + complete **Brazilian Portuguese (`pt-BR`)** translation (100% key parity verified in CI) |
| **Orin Response & Voice Language (`response_language`)** | Pulse Feed cards, daily digests, Chat, Orin Code, Discord replies, and full-duplex Live Voice (STT + TTS) | **Any human language** (English, Portuguese, Spanish, Japanese, French, German, Korean, Mandarin, Arabic, Hindi, and more) — or `auto` to match each message dynamically |

---

## Quick Start (Zero-Config)

### Windows Desktop

Download and run **[OrinSetup.exe](https://github.com/carlos-edu2367/orin/releases/latest/download/OrinSetup.exe)**. It installs under your user account (no administrator rights required), verifies the SHA-256 checksum and Ed25519 signature, creates desktop and Start Menu shortcuts, adds `orin` and `orin-code` to `PATH`, and opens Orin directly.

> [!NOTE]
> Without an EV code-signing certificate, Windows SmartScreen may show a prompt on first launch: select **More info -> Run anyway**. Every official release archive is signed with Ed25519 and verified against the pinned release public key before activation.

```powershell
# PowerShell one-liner
irm https://github.com/carlos-edu2367/orin/releases/latest/download/install.ps1 | iex

# Silent / automated installation
OrinSetup.exe --silent [--dir C:\Orin] [--to 1.0.0] [--no-shortcut] [--no-path]
```

### Linux Desktop (Ubuntu / Debian x64)

```bash
curl -fsSL https://github.com/carlos-edu2367/orin/releases/latest/download/install.sh | bash
```

Installs per-user into `~/.local/share/Orin/versions` and `~/.local/bin/orin` without `sudo`, verifies checksums and signatures, self-tests the staged binary before flipping `current`, and registers an application launcher entry.

### Self-Hosted Linux VPS (One-Command)

Run Orin 24/7 on your own Ubuntu 22.04/24.04+ or Debian 12+ server (`x86_64` or `arm64`) so **Pulse** works in the background and connects to your browser, Discord, and Android phone:

```bash
curl -fsSL https://orin.sh/install-server.sh | sudo bash -s -- --domain orin.example.com
```

What this sets up automatically:

1. Installs the unified lightweight **`orin serve`** runtime (single `combined` process by default, no separate Redis/PostgreSQL/Docker daemon required), configures `bubblewrap` per-profile sandboxing, and provisions automatic HTTPS via **Caddy**.
2. Generates a 256-bit server master key (`0600`, owned by `orin-daemon`), creates `systemd` services and scheduled backups, and prints a one-time setup link plus a terminal QR code for `/setup`.
3. **Shared AI Pool + Magic Invites for Family and Teams:** Configure one or more AI providers as a **Shared AI Pool** with optional daily fair-use budgets, then click **Invite Person** (or run `orin invite create`) to share a one-time **Magic Invite Link or QR Code**. Invited members scan the QR code or open the link, pick their name, language, and password, and immediately get `Orin Auto`, Pulse, and Live Voice — without ever touching an API key.

#### Docker Compose, Coolify, and Cloud-Init

Ready-to-use server templates live in `deploy/`:

- **Docker Compose + Caddy auto-HTTPS:** `deploy/docker-compose.yml`, `deploy/Dockerfile.server`, and `deploy/Caddyfile`
- **Coolify 1-Click Template:** `deploy/coolify-template.json`
- **Cloud-Init (Hetzner, DigitalOcean, AWS, Oracle Cloud):** `deploy/cloud-init.yaml`

See **[`docs/SERVER.md`](docs/SERVER.md)** for complete server installation, operations, environment variables, and sandbox tuning.

---

## Orin Pulse for Android (`.apk`)

Carry your Pulses in your pocket with the native **Orin Pulse** Android app (built with React Native Expo Prebuild and `@shopify/react-native-skia`).

Download the signed `.apk` from [GitHub Releases](https://github.com/carlos-edu2367/orin/releases/latest):
- **`orin-pulse-v1.0.0-arm64-v8a.apk`** — recommended for modern 64-bit Android phones (smaller download).
- **`orin-pulse-v1.0.0-universal.apk`** — compatible with all Android ABIs.

Each `.apk` is signed with Android APK Signature Scheme v2/v3/v4 (`apksigner` verified in CI) and ships with a matching `.apk.sig` Ed25519 signature.

### Highlights

- **1-Scan Zero-Config Onboarding:** Scan a **Pairing QR (`orin://pair`)** from your logged-in web session or a **Magic Invite QR (`orin://invite`)** from your server admin to create your account and pair your device atomically in one step. Direct server URL + username/password or scoped API key login is also supported.
- **Multi-Server and Multi-Profile Switching:** Connect to your personal home server and your team VPS simultaneously. Each account is cryptographically isolated in Android Keystore and namespaced MMKV storage, with instant switching in `AccountSwitcherSheet`.
- **Liquid Glass & Skia Avatars at 60/120fps:** Smooth SkSL Liquid Glass surfaces, Dot-inspired Pulse Chat, haptic Pulse Feed approval cards, and modular Skia avatars (*Aura*, *Prism*, *Solar*, *Nebula*, *Monolith*, *Orin Glass*, *Orin Soft 3D*, *Spark Spirit*, *Pixel Companion*).
- **Full-Duplex Live Voice:** Natural hands-free multilingual voice stage with barge-in, Bluetooth audio support, and real-time avatar motion.
- **Dual-Mode Zero-Knowledge Push Notifications:**
  - **Relay Mode (`ORIN_PUSH_RELAY_URL`):** Your Orin server sends only an opaque wake envelope (`server_id_hash`, `event_id`, `urgency`) — zero message text, titles, or private content ever pass through the relay. The phone wakes up and fetches the notification directly from your server over HTTPS.
  - **Google-Free Mode:** Works completely without Google Play Services via **Direct SSE Stream** (`/v1/events/mobile-stream`) or **UnifiedPush** (`ntfy`, NextPush, Sunup).

---

## Discord 2.0

Connect your Pulses to Discord in under a minute without copying developer IDs or editing config files:

- **3-Card Visual Setup Wizard:** Paste your bot token, click the **1-Click Bot Invite** link with pre-filled least-privilege permissions, and pick channels and members from a live visual picker.
- **Multi-Pulse Channel Routing:** Route your Primary Pulse and Specialist Pulses to dedicated channels, threads, or DMs.
- **Interactive Initiative Cards & Localized Commands:** Approve, snooze, or dismiss Pulse proposals directly from Discord buttons. Slash commands register native `en-US` and `pt-BR` localizations, while Pulse responds in your preferred conversation language.
- **Optional Voice & TTS Replies:** Send voice notes and receive optional spoken audio replies directly in Discord.
- **Cross-Channel `NotificationRouter`:** Approving or dismissing an initiative on Web, Desktop, Android, or Discord syncs instantly across every other channel without duplicate alerts.

---

## For Developers and Power Users

### Models, Subscriptions, and Providers

Orin is provider-agnostic. Mix existing subscriptions, API keys, and local offline models with automatic fallback and per-agent model pinning:

| Category | Supported Providers | Notes |
| :--- | :--- | :--- |
| **CLI Subscriptions** | **Anthropic Claude Code (`claude`)**, **OpenAI Codex (`codex`)**, **Google Antigravity (`agy`)** | Uses your existing subscription with live 5-hour and weekly quota rings. Native CLI tools are disabled; every tool call runs through Orin's permission-checked MCP bridge. |
| **Cloud APIs** | **OpenAI**, **Anthropic**, **Google Gemini**, **OpenRouter**, **NVIDIA NIM**, **OpenCode Zen** | Single-key onboarding, cost tracking, and automatic `Orin Auto` routing across text, vision, reasoning, audio, and media models. |
| **Custom (OpenAI-compatible)** | Any server that speaks the OpenAI API over `http` or `https`: **LM Studio**, **vLLM**, **llama.cpp**, **LiteLLM**, private gateways | Register as many as you need, each with its own name, keys, and catalog refresh. |
| **Local & Self-Hosted** | **Ollama** (local and cloud), **OpenCode** (`opencode serve`), **OmniRoute** | 100% offline inference and local semantic search embeddings, plus optional local failover routing via OmniRoute. |

### Orin Code and Pipelines

Work inside your Git repository using the Split Workbench (live preview, file tree, diffs, terminal, SHA-256 **Time Machine** checkpoints) or from the terminal:

```bash
orin code "Refactor authentication middleware and add unit tests"

# Headless automation (-p) in text, json, or stream-json
orin code -p "Run the test suite and summarize failures" --output-format text

# Continue (-c), resume (-r), or run in the background (--bg)
orin code -c -p "Fix the edge case found in the report"
orin code -p "Execute the full migration" --bg
```

- **`claude-agent-sdk` Compatibility:** Bidirectional `stream-json` control protocol (`initialize`, `can_use_tool`, `hook_callback`, `mcp_message`, `interrupt`, `rewind_files`, `set_model`, `set_permission_mode`) — point `claude-agent-sdk` at `cli_path="orin-code"`.
- **Declarative YAML Pipelines & `/goal`:** Multi-agent DAGs with parallel `map`, command/schema/verifier gates, hard token/cost/time budgets, and durable journal resume (see [`docs/PIPELINES.md`](docs/PIPELINES.md)).
- **33 Hook Events & Workspace Memory:** Supports `ORIN.md`, `CLAUDE.md`, `.orin/rules/*.md`, `.claude/rules/*.md`, MCP servers (OAuth 2.1 PKCE and stdio), Skills, Plugins, and LSP diagnostics.
- **Permission Modes & Browser Automation:** Six granular permission modes (`default`, `acceptEdits`, `plan`, `auto`, `dontAsk`, `bypassPermissions`) plus browser automation via **Playwright MCP** (`@playwright/mcp`) with human-in-the-loop handoff (see [`docs/ORIN_CODE.md`](docs/ORIN_CODE.md) and [`docs/MCP.md`](docs/MCP.md)).

<details>
<summary><b>Common <code>orin</code> CLI commands</b></summary>

```bash
orin                                        # Start local Orin and open the web UI
orin --desktop                              # Launch in the native Electron desktop window
orin --desktop --background                 # Start minimized in the system tray
orin status | logs --follow | restart | stop
orin autostart on|off|status                # Launch in background on sign-in
orin update [--check|--to VER|--rollback]   # Ed25519 + SHA-256 verified updates
orin serve [--local-voice|--multiprocess]   # Unified multi-profile server runtime
orin server init|status|doctor|backup       # VPS provisioning, health, and SQLite backups
orin invite create|list|revoke              # Magic Invite links and terminal QR codes
orin token create|list|revoke               # Scoped Personal Access Tokens (orin_pat_...)
orin user create|list|reset-password|disable|enable|quota
orin code [prompt]                          # Terminal Orin Code session
orin pipeline list|status|resume|cancel     # Manage declarative pipelines
orin doctor                                 # Collect redacted diagnostics bundle
orin db compact [--prune-days N]            # WAL checkpoint, VACUUM, integrity check
orin --uninstall                            # Remove installation and local runtime
```

</details>

---

## Architecture and Security

Orin `1.0.0` is engineered with defense-in-depth for both personal machines and internet-facing multi-profile servers:

```mermaid
flowchart LR
  subgraph Surfaces["Client Surfaces"]
    Web["Web / Electron Desktop"]
    Android["Orin Pulse Android (.apk)"]
    Discord["Discord 2.0 Bot"]
    CLI["orin code CLI / SDK"]
  end

  subgraph Core["Orin Core (Local or Linux VPS)"]
    API["FastAPI Gateway + Auth"]
    Pulse["Pulse Engine + Orin Auto"]
    Store["SQLite WAL + HKDF Secrets"]
    Sandbox["Per-Profile Sandbox (bwrap / podman)"]
  end

  Web & Android & Discord & CLI --> API
  API --> Pulse
  API --> Store
  Pulse --> Sandbox
```

- **Per-Profile Linux Sandbox (`ProfileSandboxManager`):** In server mode, shell commands, coding CLIs (`claude`, `codex`, `agy`), `mcp_stdio` servers, hooks, and project verifiers execute inside an isolated per-profile sandbox powered by **`bwrap` (Bubblewrap)** or optional **rootless `podman`**, enforced with **`cgroups v2`** memory/CPU/PID limits and user-mode networking (**`pasta` / `slirp4netns`**) that blocks host loopback, private RFC1918 LAN ranges, and cloud metadata endpoints (`169.254.169.254`). Startup runs a mandatory fail-closed sandbox self-test.
- **Per-Profile Cryptographic Secret Isolation:** Provider API keys, OAuth tokens, and push credentials are encrypted at rest with `ProviderSecretCipher` using **HKDF keys derived per profile** (`user_id`), write-only at the API boundary, and automatically redacted from logs.
- **Zero-Leak Profile Partitioning:** Every domain table and filesystem root (`<data>/users/<user_id>/`) is strictly scoped to its owner. Cross-profile lookups invariably return `404 Not Found` (continuously verified by `tests/integration/api/test_profile_isolation.py`).
- **Taint Propagation & Fail-Closed Permissions:** External inputs (web fetches, untrusted repos, incoming messages) are tainted so Pulse cannot auto-execute privileged actions from prompt injection. Shell commands are AST-parsed via `tree-sitter` (fail-closed on ambiguous syntax or sensitive paths like `.git/`, `.orin/`, `.env*`), and Workspace Trust gates repository-defined hooks and MCP configs.
- **Hardened Auth & Signed Releases:** Argon2id password hashing, constant-time login checks, progressive brute-force rate limiting, rotating Device Sessions with refresh-token replay revocation, scoped Personal Access Tokens (`pulse:read`, `pulse:interact`, `pulse:approve`, `code:full`, `admin`), ephemeral 30-second stream tickets for SSE/WebSockets, and fail-closed Ed25519 signature verification for every official release.

---

## Local Development

Requirements: **Python 3.13+**, **[uv](https://docs.astral.sh/uv/)**, and **Node.js 22+**.

```bash
# 1. Install backend and frontend dependencies
uv sync --frozen --all-groups
npm --prefix frontend ci && npm --prefix frontend run build

# 2. Run Orin from source
uv run orin

# Optional: editable CLI shims (`orin` and `orin-code`) and Vite hot reload
uv tool install --editable .
npm --prefix frontend run dev -- --host 127.0.0.1
```

### Verification Suite

```bash
# Backend unit tests, profile isolation, lint baseline, and linear Alembic head
uv run pytest -q tests/unit
uv run pytest -q tests/integration/api/test_profile_isolation.py
uv run python scripts/check_ruff_baseline.py
uv run alembic heads

# Frontend typecheck, lint, build, and unit tests (includes design-guard and i18n-guard)
cd frontend && npm run typecheck && npm run lint && npm run build && npx vitest run

# Desktop Electron shell
node --check desktop/electron/main.cjs && cd desktop && npm test

# Mobile Android workspace (mobile/)
cd mobile && npm ci && npm run typecheck && npm run lint && npm test
```

> [!TIP]
> On **Node 26**, Node's experimental built-in `localStorage` conflicts with Vitest jsdom tests. Run frontend tests with `NODE_OPTIONS=--no-experimental-webstorage`.

---

## Documentation

| Guide | Contents |
| :--- | :--- |
| [`docs/releases/1.0.0.md`](docs/releases/1.0.0.md) | Official Orin `v1.0.0` release notes, upgrade guide, and Ed25519 verification |
| [`docs/orin-1.0/README.md`](docs/orin-1.0/README.md) | Complete Orin `1.0.0` architecture and product specification index ([PT-BR](docs/orin-1.0/README.pt-BR.md)) |
| [`docs/SERVER.md`](docs/SERVER.md) | Self-hosted Linux VPS setup, `orin serve`, `orin server`, sandboxing, Shared AI Pool, and push config |
| [`docs/LAUNCHER.md`](docs/LAUNCHER.md) | Local and Desktop launcher, background tray mode, CLI subcommands, and Ed25519 auto-updates |
| [`docs/ORIN_CODE.md`](docs/ORIN_CODE.md) | Orin Code workbench, CLI, permissions, hooks, agents, and settings |
| [`docs/PIPELINES.md`](docs/PIPELINES.md) | Declarative YAML pipelines, gates, budgets, resume journal, and `/goal` |
| [`docs/MCP.md`](docs/MCP.md) | MCP connectors, lazy loading, OAuth 2.1 PKCE, and `mcp serve` |
| [`docs/PLUGINS.md`](docs/PLUGINS.md) | Plugins, hooks, LSP diagnostics, and marketplaces |
| [`docs/CREATING_SKILLS.md`](docs/CREATING_SKILLS.md) | Authoring custom Skills |
| [`docs/RETRIEVAL.md`](docs/RETRIEVAL.md) | Local semantic search and embeddings |
| [`docs/OMNIROUTE.md`](docs/OMNIROUTE.md) | Multi-account failover routing with OmniRoute |
| [`VISAO_GERAL.md`](VISAO_GERAL.md) / [`DESIGN.md`](DESIGN.md) | Product overview and design system reference |

---

<div align="center">

Distributed under the [MIT License](LICENSE).

</div>
