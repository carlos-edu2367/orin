# Orin 1.0.0 — Visão de Produto, Arquitetura-Alvo e Índice de Especificações

**Idiomas:** [English](./README.md) · **Português (BR)**

> **Sua IA não deveria esperar você perguntar — nem exigir um programador para configurar.**
> De um workspace técnico de agentes para uma inteligência pessoal proativa, pronta para usar e acessível a qualquer pessoa, rodando com segurança no seu dispositivo ou no seu próprio servidor.

**Base de partida:** Orin `v0.14.2` (migração Alembic `0080`)
**Versão-alvo:** Orin `v1.0.0`
**Status:** Especificação Aprovada de Produto, UX e Arquitetura de Engenharia

---

## 1. O que é o Orin 1.0.0

A versão `1.0.0` marca a transição do Orin para um produto de padrão consumidor em torno de **quatro pilares integrados**, abrindo o Orin para **pessoas não-técnicas** (empreendedores, criadores, gestores, pesquisadores, estudantes, famílias e equipes) sem perder absolutamente nada do poder de engenharia do `Orin Code` e do `Orin Chat`:

1. **Feito para Pessoas Não-Técnicas & Pronto de Fábrica ("Zero-Config First"):**
   - Configuração em menos de 60 segundos com tudo funcionando de fábrica no que for possível: roteamento automático de modelos (`Orin Auto`), leitura nativa de PDFs/planilhas/web/voz, templates de 1 clique para criar Pulses, **Pool Compartilhado de IA no Servidor** (para que convidados usem tudo imediatamente sem nunca ver uma API Key) e convites/pareamento em 1 leitura de QR Code.
   - *Progressive Disclosure* oculta jargões técnicos (`worktrees`, `MCP stdio`, `token caps`, `cron`, `SOUL.md`) atrás de linguagem humana limpa por padrão, revelando os controles avançados de engenharia automaticamente quando o **Modo Desenvolvedor / Orin Code** estiver ativo.
2. **Interfaces e READMEs Nativos em Inglês + Tradução em Português + Resposta em Qualquer Idioma:**
   - **Inglês (`en`) como idioma nativo/canônico** de todas as interfaces (Web, Desktop, App Android, CLI e Discord) e dos `README.md` do repositório, acompanhado de **tradução completa de primeira classe em Português (`pt-BR`)** validada automaticamente na CI.
   - **Idioma de Resposta Livre (`response_language`):** totalmente desacoplado do idioma da tela. O Orin (`Pulse`, `Chat`, `Code`, `Voz ao Vivo` e resumos proativos) conversa, fala e escreve no **idioma de preferência do usuário** — qualquer idioma do mundo (Espanhol, Japonês, Francês, Alemão, Coreano, Português, Inglês, etc., ou acompanhando automaticamente o idioma da mensagem).
3. **Pulse (Evolução e Substituição Definitiva do Orin Friend):**
   - Tratado na interface apenas como **Pulse**, inspirado nos *Dots* do ChatGPT e potencializado pelo núcleo multiagente do Orin: memória direcional persistente, ciclo autônomo *Observar → Refletir → Decidir → Planejar → Agir → Aprender*, checagem de deltas sem custo de LLM quando ocioso e suporte a **1 Pulse Principal + múltiplos Pulses Especialistas por perfil** — útil tanto para vida pessoal, estudos e negócios quanto para orquestração de engenharia de software.
4. **Servidor VPS First-Class + UI "Orin Liquid Glass" & App Android Dedicado (`.apk`):**
   - Instalação em 1 comando ou templates de 1 clique na nuvem com Wizard Web visual e **sandbox Linux isolado por perfil** (permitindo rodar com segurança tanto o **Pulse** quanto sessões completas de **Orin Code** por perfil).
   - Reconstrução estética **Orin Liquid Glass** (minimalismo translúcido estilo Apple/visionOS, header enxuto de 3 zonas e unificação das 25 telas de Settings em 6 hubs claros) acompanhada do **aplicativo nativo Android (`.apk` em React Native + Skia)** exclusivo para o Pulse.

### O que permanece intacto em essência
- **Orin Code** e **Orin Chat** continuam sendo cidadãos de primeira classe no Windows Desktop, na Web (local ou VPS) e via Discord. O Orin **não** vira apenas o Pulse; o Pulse passa a ser a camada viva e proativa que entende os objetivos do usuário e aciona `Orin Chat`, `Orin Code` e subagentes quando necessário.
- **Execução Windows Local-First** (`orin` e `orin --desktop` via Electron) e **integração Discord** são mantidas e aprimoradas.

---

## 2. Decisões Estruturais Consolidadas

| Eixo | Decisão Aprovada | Implicação Arquitetural |
| --- | --- | --- |
| **Público & Padrão de UX/UI** | **Acessível a Não-Técnicos + Zero-Config** | Padrão estético Apple/Dots; onboarding `< 60s`; roteador inteligente `Orin Auto`; pool de IA compartilhado na VPS + convites mágicos por QR; jargão técnico oculto por padrão. |
| **Arquitetura de Idiomas** | **UI/READMEs nativos em `en` + tradução `pt-BR` + `response_language` universal** | Sistema de dois eixos: `ui_locale` (`en` fonte canônica + `pt-BR` 100% paridade) separado de `response_language` (qualquer idioma humano ou `auto` para Chat, Voz e Pulse). Fim de prompts PT-BR hardcoded no backend. |
| **Transição Friend → Pulse** | Substituição integral com migração automática sem perda | `user_friend_personas`, `SOUL.md`, conversa singleton e `friend_session_watches` migram na revisão `0081+` para o **Pulse Principal** de cada perfil. |
| **Modelo Multi-Pulse** | **1 Pulse Principal + Pulses Extras** por perfil (`user_id`) | O Pulse Principal detém a memória direcional central; Pulses Extras (criados com templates de 1 clique ou do zero) atuam em projetos/temas com mascote, voz, autonomia (`0–4`), ritmo e canais próprios. |
| **Execução em VPS (`orin serve`)** | **Execução completa com Sandbox por perfil** (Pulse + Orin Code) | Destrava `shell`, `mcp_stdio` e CLIs no modo servidor (`capabilities.py`) confinados em namespaces/containers Linux por perfil (`<data>/users/<user_id>/`), `cgroups v2` e proxy anti-SSRF. |
| **Mascotes do Pulse** | **Coleção Mista: Orbs Luminosos + Mascotes Figurativos** | Motor unificado `<PulseAvatar />` (Web SVG/WebGL/CSS + Mobile Skia) com Orbs refrativos fluidos (*Aura*, *Prism*, *Solar*, *Nebula*, *Monolith*) e mascotes expressivos (*Orin Glass*, *Orin Soft 3D*, *Spark Spirit*, *Pixel Companion*). |
| **App Mobile (`.apk`)** | **React Native (Expo Prebuild) + `@shopify/react-native-skia`** | Aplicativo Android nativo 60/120fps exclusivo do Pulse: shaders SkSL Liquid Glass, conexão em 1 leitura de QR, troca rápida de perfis/servidores, voz ao vivo multilíngue e Push Notifications híbrido. |
| **Redesign Web/Desktop** | **Minimalismo Liquid Glass + Centro Único de Settings** | Header de Chat/Code reduzido de ~12 controles para 3 zonas limpas; fusão do `PreferencesModal` e das 25 rotas `/settings/*` em 6 categorias intuitivas com busca instantânea. |

---

## 3. Matriz de Superfícies do Orin 1.0.0

| Capacidade | Windows / Desktop Local | Web em Servidor VPS | App Android (`.apk`) | Discord Bridge 2.0 |
| --- | --- | --- | --- | --- |
| **Onboarding Zero-Config** | Auto-detecta idioma, mic e IAs logadas | Link/QR de Convite Mágico + Wizard Web | Pareamento ou Convite em 1 QR Scan | Wizard Visual de 3 Passos |
| **Pulse (Feed, Propostas, Aprovações)** | Completo | Completo | Completo (Nativo + Swipes Hápticos) | Completo (Cards + Botões) |
| **Pulse Live Voice (Multilíngue)** | Completo | Completo | Completo (Full-Duplex + Bluetooth) | Áudios + Resposta TTS Opcional |
| **Criação e Personalização de Pulses** | Completo (Templates + Studio) | Completo (Templates + Studio) | Completo (Templates + Studio) | Comandos rápidos `/pulse` |
| **Orin Chat & Rotinas Não-Técnicas** | Completo | Completo | Chat contínuo com Pulses + Anexos | Canais e Threads vinculados |
| **Orin Code (Shell, CLIs, Bancada)** | Nativo no Host | Completo (Sandbox por Perfil) | Cards de Progresso e Aprovações | Cards de Progresso e `/code` |
| **Notificações Proativas** | Toast Nativo Electron/SO | Web Push / SSE Live | Push Rico Android (Ações 1-toque) | Canal/DM por Pulse + Digest |
| **Idiomas da UI / Idioma de Resposta** | `en`, `pt-BR` / **Qualquer Idioma** | `en`, `pt-BR` / **Qualquer Idioma** | `en`, `pt-BR` / **Qualquer Idioma** | `en`, `pt-BR` / **Qualquer Idioma** |

---

## 4. Índice da Documentação `docs/orin-1.0/`

Toda a especificação da versão `1.0.0` está organizada em sete documentos modulares:

1. **[01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md](./01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md)**
   Visão do Pulse para não-técnicos e engenheiros, Templates de 1 clique, arquitetura `Principal + Extras`, Grafo de Objetivos, ciclo cognitivo de 6 etapas (coletores de vida/negócios + código), autonomia `0–4`, schemas (`0081+`) e contratos REST/SSE.
2. **[02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md](./02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md)**
   Instalação 1-comando / 1-clique em nuvem, Wizard Web de setup, Pool Compartilhado de IA e Links/QRs Mágicos de Convite para perfis não-técnicos, Sandbox Linux por perfil, proxy anti-SSRF, Device Sessions e API Keys com escopo.
3. **[03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md](./03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md)**
   Tokens *Orin Liquid Glass*, `<PulseAvatar />` misto (Orbs + Mascotes), header minimalista de 3 zonas com `Orin Auto`, interface adaptativa (Simples vs. Desenvolvedor), workspace `/pulse` e unificação das 25 telas de Settings em 6 hubs.
4. **[04-APP-ANDROID-APK-PULSE.md](./04-APP-ANDROID-APK-PULSE.md)**
   Arquitetura do `.apk` nativo (`mobile/` com Expo Prebuild + React Native Skia), shaders SkSL Liquid Glass, setup zero-config em 1 QR scan, multi-servidor/multi-perfil, Feed, Voice Stage multilíngue, Chat e Push Notifications Zero-Knowledge.
5. **[05-DISCORD-2.0-E-CANAIS-PROATIVOS.md](./05-DISCORD-2.0-E-CANAIS-PROATIVOS.md)**
   Wizard visual amigável de 3 passos para Discord (zero IDs manuais), roteamento Multi-Pulse, slash commands/botões localizados (`en` + `pt-BR`), respostas multilíngues em texto/voz e `NotificationRouter`.
6. **[06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md](./06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)**
   Migração sem perda da `v0.14.2`, plano de conversão do `README.md` raiz (`en`) + `README.pt-BR.md`, cronograma em 6 ondas, mapa de arquivos e invariantes obrigatórios.
7. **[07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md](./07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)**
   Especificação transversal da Arquitetura de Dois Eixos de Idioma (`ui_locale` `en`/`pt-BR` vs. `response_language` universal), auditoria de remoção de strings PT-BR hardcoded no backend, mecânicas Zero-Config Out-of-the-Box, tabela de Vocabulário Humano e Gates de Qualidade de UX.

### Planos Táticos por Onda (`docs/orin-1.0/plans/`)
- **Onda 1:** **[plans/onda-1-servidor-sandbox-e-auth.md](./plans/onda-1-servidor-sandbox-e-auth.md)** — Runtime VPS unificado (`combined`), Sandbox Linux por perfil (`bwrap` + `pasta`/`slirp4netns` + Bridge MCP via UDS), segredos HKDF v2, pareamento QR mobile, Convites Mágicos, Shared AI Pool + `Orin Auto` e UI funcional da Onda 1 (`WS1.1`–`WS1.7`).
