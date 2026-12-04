# Orin 1.0.0 — Product Vision, Target Architecture & Specification Index

**Languages:** **English** · [Português (BR)](./README.pt-BR.md)

> **Your AI shouldn't wait for you to ask — and shouldn't require a developer to set up.**
> From a technical agent workspace to an effortless, proactive personal intelligence crafted for everyone, running securely on your device or your own server.

**Baseline:** Orin `v0.14.2` (Alembic migration `0080`)
**Target Release:** Orin `v1.0.0`
**Status:** Product, UX & Engineering Architecture Specification

---

## 1. What Orin 1.0.0 Is

Orin `1.0.0` marks the transition of Orin into a consumer-grade product built around **four core pillars**, expanding from power engineers to **non-technical people** (entrepreneurs, creators, researchers, students, operators, families, and teams) without sacrificing a single capability of `Orin Code` or `Orin Chat`:

1. **Built for Non-Technical People & Ready Out of the Box ("Zero-Config First"):**
   - Setup in under 60 seconds with intelligent defaults pre-configured: automatic model routing (`Orin Auto`), built-in document/spreadsheet/web/voice capabilities, 1-click Pulse starter templates, **Instance Shared AI Pools** on servers (so invited members never have to touch an API key), and 1-scan QR Code pairing/invites.
   - Progressive disclosure hides technical jargon (`worktrees`, `MCP stdio`, `token caps`, `cron`, `SOUL.md`) behind clean human language by default, while automatically unlocking full engineering controls when **Developer / Code Mode** is active.
2. **Global-First Localization + Universal Multilingual Intelligence:**
   - **Native English (`en`) interfaces and READMEs** across Web, Desktop, Mobile Android, CLI, and Discord, paired with complete first-class **Portuguese (`pt-BR`) translations** enforced in CI.
   - **Open Response Language (`response_language`):** completely decoupled from the UI language. Orin (`Pulse`, `Chat`, `Code`, `Live Voice`, and proactive digests) speaks and writes in **any language the user prefers** (Spanish, Japanese, French, German, Korean, Portuguese, English, etc. — or dynamically follows the user's message language).
3. **Pulse (Full Evolution & Replacement of Orin Friend):**
   - Presented in the UI simply as **Pulse**, inspired by ChatGPT *Dots* and powered by Orin's multi-agent core: persistent directional memory, an autonomous *Observe → Reflect → Decide → Plan → Act → Learn* loop, zero-LLM delta checks when idle, and **1 Primary Pulse + Multiple Specialist Pulses per profile** — equally capable of life/business/research workflows and deep software engineering orchestration.
4. **First-Class VPS Server + "Orin Liquid Glass" UI & Dedicated Android `.apk`:**
   - Effortless 1-command / 1-click cloud server deployment with strict multi-profile Linux sandboxing (enabling safe execution for both **Pulse** and **Orin Code** sessions per user profile).
   - Complete visual overhaul into **Orin Liquid Glass** (Apple/visionOS-inspired minimal translucent surfaces, 3-zone clean headers, and 25 fragmented settings screens unified into 6 clear hubs) alongside a native **Android `.apk` (`React Native + Skia`)** built exclusively for carrying Pulse in your pocket.

### What Stays Intact at the Core
- **Orin Code** and **Orin Chat** remain first-class citizens on Windows Desktop, Web (local or VPS), and Discord. Orin does **not** become "only Pulse" — Pulse becomes the proactive companion layer that understands the user's goals and orchestrates `Orin Chat`, `Orin Code`, and specialist agents whenever needed.
- **Local-First Windows execution** (`orin` and `orin --desktop` via Electron) and **Discord integration** remain fully supported and upgraded.

---

## 2. Consolidated Architectural Decisions

| Dimension | Approved Decision | Architectural Implication |
| --- | --- | --- |
| **Target Audience & UX Bar** | **Non-Technical First + Zero-Config Defaults** | Consumer-grade Apple/Dots polish; `< 60s` onboarding; `Orin Auto` smart model router; shared server AI pool + magic QR invites; developer jargon hidden until needed. |
| **Language Architecture** | **Native `en` UI/READMEs + `pt-BR` UI Translation + Open `response_language`** | Two-axis system: `ui_locale` (`en` canonical source + `pt-BR` 100% parity) decoupled from `response_language` (any human language or `auto` across Chat, Voice, and Pulse). All hardcoded PT-BR backend prompts removed. |
| **Friend → Pulse Transition** | Full replacement with lossless automatic migration | `user_friend_personas`, `SOUL.md`, singleton chat, and `friend_session_watches` migrate in Alembic `0081+` into each profile's **Primary Pulse**. |
| **Multi-Pulse Topology** | **1 Primary Pulse + Extra Pulses** per profile (`user_id`) | Primary Pulse holds the holistic profile memory; Extra Pulses (created from 1-click templates or custom) scope to specific projects/areas with independent avatar, voice, autonomy (`0–4`), pace, and channels. |
| **VPS Execution (`orin serve`)** | **Full Per-Profile Sandboxed Execution** (Pulse + Orin Code) | Unlocks `shell`, `mcp_stdio`, and CLIs in server mode (`capabilities.py`) inside per-user Linux namespaces/containers (`<data>/users/<user_id>/`), cgroups v2 quotas, and anti-SSRF egress proxy. |
| **Pulse Avatars** | **Hybrid Collection: Luminous Orbs + Expressive Mascots** | Unified `<PulseAvatar />` engine (Web SVG/WebGL/CSS + Mobile Skia) offering fluid refractive Orbs (*Aura*, *Prism*, *Solar*, *Nebula*, *Monolith*) and evolved mascots (*Orin Glass*, *Orin Soft 3D*, *Spark Spirit*, *Pixel Companion*). |
| **Mobile App (`.apk`)** | **React Native (Expo Prebuild) + `@shopify/react-native-skia`** | Native 60/120fps Android app dedicated to Pulse: SkSL Liquid Glass shaders, 1-scan QR setup, multi-server & multi-profile switcher, full-duplex Live Voice, and zero-knowledge hybrid Push Notifications. |
| **Web/Desktop Redesign** | **Minimalist Liquid Glass + Unified Settings Hub** | Chat/Code header distilled from ~12 items to 3 clean zones; `PreferencesModal` + 25 `/settings/*` routes merged into a single searchable Settings Center with 6 intuitive hubs. |

---

## 3. Orin 1.0.0 Surface Matrix

| Capability | Windows / Local Desktop | Web on VPS Server | Android App (`.apk`) | Discord Bridge 2.0 |
| --- | --- | --- | --- | --- |
| **Zero-Config Onboarding** | Auto-detects OS, mic & signed-in AI | 1-Click Magic Invite / Web Wizard | 1-Scan QR Pairing / Invite | 3-Step Visual Bot Wizard |
| **Pulse (Feed, Initiatives, Approvals)** | Full | Full | Full (Native + Haptic Swipes) | Full (Embeds + Action Buttons) |
| **Pulse Live Voice (Multilingual)** | Full | Full | Full (Full-Duplex + Bluetooth) | Voice Notes + Optional TTS Reply |
| **Create & Customize Pulses** | Full (Templates + Studio) | Full (Templates + Studio) | Full (Templates + Studio) | Quick `/pulse` Slash Commands |
| **Orin Chat & Everyday Workflows** | Full | Full | Continuous Pulse Chat + Files | Linked Channels & Threads |
| **Orin Code (Shell, CLIs, Workbench)** | Native on Host | Full (Per-Profile Sandbox) | Progress Cards & Approvals | Progress Cards & `/code` |
| **Proactive Notifications** | Native OS / Electron Toast | Web Push / Live SSE | Rich Android Push (1-Tap Actions) | Per-Pulse Channel/DM + Digest |
| **UI Languages / Agent Reply Languages** | `en`, `pt-BR` / **Any Language** | `en`, `pt-BR` / **Any Language** | `en`, `pt-BR` / **Any Language** | `en`, `pt-BR` / **Any Language** |

---

## 4. High-Level System Architecture

```text
+---------------------------------------------------------------------------------------------------+
|                                        USER SURFACES                                              |
|                                                                                                   |
|  [Orin Desktop / Web SPA]          [Orin Pulse Android APK]             [Discord Bot 2.0]         |
|  Liquid Glass UI (EN + PT-BR)      React Native + Skia (EN + PT-BR)     Localized Slash & Cards   |
|  Adaptive UX (Simple <-> Dev)      1-Scan QR + Multi-Profile/Server     Visual Channel Routing    |
+-----------------+----------------------------------+------------------------------+---------------+
                  | Cookie+CSRF (Web)                | Device Token / API Key + TLS | Gateway/REST
                  v                                  v                              v
+---------------------------------------------------------------------------------------------------+
|                               EDGE & SECURITY LAYER (GATEWAY)                                     |
|  - Progressive Rate Limiting / Brute-Force Guard / Magic Invite & QR Pairing Tokens               |
|  - Strict Per-Profile Isolation (404 Cross-Profile Invariant + Per-User HKDF Secret Derivation)   |
|  - Multiplexed Global SSE + Ephemeral WS/Voice Tickets + Dual-Mode Push Notification Dispatcher   |
+-------------------------------------------------+-------------------------------------------------+
                                                  |
+-------------------------------------------------v-------------------------------------------------+
|                                     ORIN 1.0 CORE (BACKEND)                                       |
|                                                                                                   |
|  +-------------------------------+   +---------------------------+   +-------------------------+  |
|  |         PULSE ENGINE          |   |   SMART ROUTING & AGENTS  |   |   MEMORY & MULTILINGUAL |  |
|  | - Primary + Specialist Pulses |-->| - "Orin Auto" Model Router|<->| - Directional Goal Graph|  |
|  | - Life/Work & Code Collectors |   | - Shared Instance AI Pool |   | - Biographical Memory   |  |
|  | - Observe->Reflect->Decide->  |   | - Explorer / Claude /     |   | - LanguagePolicy (Any   |  |
|  |   Plan->Act->Learn Loop       |   |   Antigravity / Codex     |   |   Preferred Language)   |  |
|  | - Autonomy Levels 0..4        |   | - Isolated Git Worktrees  |   | - SOUL.md Glass-Box Sync|  |
|  +-------------------------------+   +-------------+-------------+   +-------------------------+  |
|                                                    |                                              |
+----------------------------------------------------+----------------------------------------------+
                                                     |
+----------------------------------------------------v----------------------------------------------+
|                         EXECUTION RUNTIME (LOCAL WINDOWS OR VPS SANDBOX)                          |
|  - Local Windows: Direct Supervisor with zero-config bundled tools in trusted user folders        |
|  - VPS Server: Per-Profile Linux Sandbox (Bubblewrap / Rootless Container + cgroups v2 + Proxy)   |
|    Isolates shell, CLIs (per-user HOME), MCP stdio, Playwright Browser, and Preview Tunnels       |
+---------------------------------------------------------------------------------------------------+
```

---

## 5. Specification Suite Index (`docs/orin-1.0/`)

The complete engineering and design specification for Orin `1.0.0` is organized into seven modular chapters (engineering deep-dives authored in PT-BR with canonical English UI/prompt definitions):

1. **[01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md](./01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md)**
   Pulse product vision for both non-technical users and engineers, 1-click Starter Templates, `Primary + Extra` topology, Directional Goal Graph, 6-stage proactive engine (life/work + code collectors), autonomy levels `0–4`, database schemas (`0081+`), and REST/SSE contracts.
2. **[02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md](./02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md)**
   1-command / 1-click cloud VPS installation, Visual Web Setup Wizard, Instance Shared AI Pool & Magic Invite Links for zero-config non-technical members, per-profile Linux sandbox for Pulse and Orin Code, anti-SSRF proxy, Device Sessions, and scoped API Keys.
3. **[03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md](./03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md)**
   *Orin Liquid Glass* design tokens (`design-guard.test.ts` compliant), hybrid `<PulseAvatar />` (Luminous Orbs + Mascots), clean 3-zone header with `Orin Auto`, adaptive non-technical vs. developer UI, `/pulse` workspace, and unification of 25 settings screens into 6 intuitive hubs.
4. **[04-APP-ANDROID-APK-PULSE.md](./04-APP-ANDROID-APK-PULSE.md)**
   Native Android `.apk` architecture (`mobile/` with Expo Prebuild + React Native Skia), SkSL Liquid Glass shaders, 1-scan QR zero-config setup, multi-server/multi-profile switcher, Feed, multilingual Voice Stage, Chat, Studio, and zero-knowledge hybrid Push Notifications.
5. **[05-DISCORD-2.0-E-CANAIS-PROATIVOS.md](./05-DISCORD-2.0-E-CANAIS-PROATIVOS.md)**
   Beginner-friendly 3-step visual Discord wizard (zero manual IDs), Multi-Pulse channel routing, localized slash commands/buttons (`en` + `pt-BR`), multilingual voice/text replies, and cross-channel `NotificationRouter`.
6. **[06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md](./06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)**
   Lossless `v0.14.2 → v1.0.0` migration plan, root `README.md` (`en`) + `README.pt-BR.md` rollout, 6 implementation waves, repository impact map, and mandatory CI/security invariants.
7. **[07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md](./07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)**
   Cross-cutting specification for the Two-Axis Language Architecture (`ui_locale` `en`/`pt-BR` vs. universal `response_language`), backend prompt de-hardcoding audit, Zero-Config Out-of-the-Box mechanics, Human Vocabulary table, and Consumer UX Quality Gates.

### Tactical Wave Implementation Plans (`docs/orin-1.0/plans/`)
- **Wave 1:** **[plans/onda-1-servidor-sandbox-e-auth.md](./plans/onda-1-servidor-sandbox-e-auth.md)** — VPS unified runtime, per-profile Linux sandbox (`bwrap` + `pasta`/`slirp4netns` + UDS MCP bridge), HKDF v2 secrets, Device QR pairing, Magic Invites, Instance Shared AI Pool + `Orin Auto` router, and functional Wave 1 UI (`WS1.1`–`WS1.7`).
