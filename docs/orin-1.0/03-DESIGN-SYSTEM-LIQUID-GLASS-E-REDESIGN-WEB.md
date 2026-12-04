# 03 — Design System "Orin Liquid Glass" e Redesign Web/Desktop

## 1. Direção Estética: Minimalismo Translúcido Estilo Apple / Dots

A interface do Orin `1.0.0` evolui do tema escuro denso para o **Orin Liquid Glass**: superfícies translúcidas em camadas, bordas especulares de refração (`1px`), tipografia limpa com respiro generoso, animações físicas de mola (`motion/react`) e redução drástica de ruído cognitivo.

### 1.1 Princípios Visuais Extraídos das Referências
1. **Atmosfera Profunda, Zero Poluição:** fundos escuros orgânicos (`Carbon`, `Midnight`, `Orin Dark`, e variante clara `Warm Frosted`) com halos atmosféricos sutis (`radial-gradient` difuso de baixíssima opacidade vindo do estado do Pulse/Orb ativo), sem grades pesadas nem divisórias desnecessárias.
2. **Liquid Glass Real em Controles Flutuantes:** pílulas de topo (seletor de modelo/Pulse), popovers, modais, barras de input (`Composer`) e cards de decisão usam vidro em múltiplas camadas:
   - `backdrop-filter: blur(var(--orin-glass-blur)) saturate(160%)`
   - Preenchimento translúcido graduado (`linear-gradient(145deg, var(--orin-glass-fill-top), var(--orin-glass-fill-bottom))`)
   - Borda especular de `1px` simulando incidência luminosa superior-esquerda (`inset 0 1px 0 var(--orin-glass-highlight)`)
   - Raio generoso contínuo (`border-radius: 9999px` em pílulas/inputs e `24px–32px` em cards e sheets).
3. **Hierarquia de Foco Único & Acessível para Não-Técnicos:** cada tela possui apenas **1 ação primária de alto contraste** (ex.: botão pílula sólido claro/accent) e no máximo **2–3 controles visíveis de primeiro nível**; jargões de engenharia ficam ocultos por padrão no `Standard Mode` (revelados automaticamente no `Developer Mode` para quem usa `Orin Code`), e ações secundárias vivem em menus contextuais de vidro (`⋯`) ou paleta de comandos (`Ctrl+K`).
4. **Inglês Nativo (`en`) + Tradução Completa em Português (`pt-BR`):** todas as telas, botões, estados vazios e mensagens de erro da interface são escritos nativamente em inglês com tradução `pt-BR` de paridade 100% (`i18n-guard.test.ts`), totalmente desacoplados do idioma livre em que a IA conversa com o usuário (detalhado no capítulo `07`).

### 1.2 Conformidade Estrita com `design-guard.test.ts`
Todos os novos estilos respeitam integralmente `frontend/tests/unit/design-guard.test.ts`:
- **Zero classes de cor crua do Tailwind** (`bg-slate-*`, `text-violet-*`, etc.) e **zero `text-[Npx]` arbitrário** em `.ts/.tsx`.
- **Zero `@media (prefers-color-scheme)` solto em CSS** — todo chaveamento passa pelos atributos de tema do `ThemeContext` (`html[data-theme="..."]`) em tokens CSS centralizados:

```css
:root {
  --orin-glass-blur-sm: 14px;
  --orin-glass-blur-md: 28px;
  --orin-glass-blur-lg: 44px;
  --orin-glass-fill-subtle: rgb(var(--orin-surface-rgb) / 0.42);
  --orin-glass-fill-elevated: rgb(var(--orin-surface-rgb) / 0.64);
  --orin-glass-border: rgb(255 255 255 / 0.09);
  --orin-glass-highlight: rgb(255 255 255 / 0.18);
  --orin-glass-shadow: 0 20px 50px rgb(0 0 0 / 0.38), inset 0 1px 0 var(--orin-glass-highlight);
  --orin-radius-pill: 9999px;
  --orin-radius-card: 24px;
  --orin-radius-sheet: 32px;
  --orin-spring-snappy: cubic-bezier(0.22, 1, 0.36, 1);
}
```

- **Performance e Acessibilidade:** quando `reduceMotion` estiver ativo ou a janela Desktop estiver desfocada, animações contínuas de shaders/partículas pausam automaticamente (preservando a otimização da `v0.14.0`).

---

## 2. Sistema Misto de Mascotes do Pulse (`<PulseAvatar />`)

Substituímos o antigo componente isolado `OrinMascot.tsx` e `LiveOrb.tsx` por uma arquitetura unificada `<PulseAvatar />` que atende à escolha **Misto: Orbs Luminosos + Mascotes Figurativos**, permitindo que cada Pulse do perfil tenha sua própria identidade visual:

### 2.1 Família A — Orbs Luminosos (Inspirados em Dots / Aura)
Esferas refrativas fluidas com gradientes internos vivos, brilho especular de vidro e resposta orgânica ao áudio/estado:
1. **`Aura` (Padrão do Pulse Principal):** esfera iridescente ciano-violeta-magenta com refração interna suave e halo respiratório (fiel à referência `Voice Chat`).
2. **`Prism`:** núcleo cristalino facetado com dispersão cromática sutil nas bordas.
3. **`Solar`:** plasma quente âmbar/coral com pulsação calma e acolhedora.
4. **`Nebula`:** nuvem de partículas orbitais contidas dentro de uma gota de vidro escuro.
5. **`Monolith`:** esfera minimalista monocromática prata/grafite líquido para foco editorial puro.

### 2.2 Família B — Mascotes Figurativos Evoluídos
Para quem prefere um companheiro com presença de personagem sem perder a estética Liquid Glass:
1. **`Orin Glass`:** evolução translúcida em vidro 3D suave da silhueta clássica do Orin, com olhos luminosos minimalistas e refração de borda.
2. **`Orin Soft 3D`:** versão fosca aveludada com expressões sutis de olhar e aceno.
3. **`Spark Spirit`:** forma geométrica flutuante viva com expressões geométricas minimalistas.
4. **`Pixel Companion`:** variante retrô-moderna integrada aos personagens da Cena (`CharactersSection`).

### 2.3 Máquina de Estados Semânticos Unificada
Tanto Orbs quanto Mascotes respondem exatamente aos mesmos 9 estados em todas as superfícies (Header, `/pulse`, Voice Stage e APK Android):
- `idle` (respiração lenta 0.2Hz)
- `observing` (varredura suave do núcleo / olhar atento)
- `reflecting` (rotação fluida interna / ondas concêntricas)
- `orchestrating` (satélites luminosos indicando subagentes em ação)
- `listening` (expansão reativa ao volume RMS do microfone + halo)
- `speaking` (modulação harmônica sincronizada às frequências da voz TTS)
- `needs_approval` (pulso âmbar/violeta calmo convidando decisão)
- `celebrating` (explosão curta e elegante de partículas refrativas ao concluir meta)
- `paused` / `sleeping` (vidro translúcido repousando em baixa luminância)

---

## 3. Reconstrução Radical do Header (`ChatPage` e `WorkspaceShell`)

### 3.1 Diagnóstico do Problema Atual (`v0.14.2`)
Hoje `WorkspaceShell.tsx` + `ChatPage.tsx` renderizam simultaneamente até **12 elementos** na barra superior: `ModelPicker`, badge `>_`, chip de projeto, `PinnedSessionTabs`, `Histórico`, `Bancada` / `Abrir no Code`, switch `Chat | Cena`, `ContextIndicator`, `Pasta+`, `Tarefas`, `Transcrição`, `Personalizar`, `Configurar Voz`, botão `Conversar por voz` e `OrinActivityCenter`.

### 3.2 Novo Header Minimalista de 3 Zonas (`v1.0.0`)
Mantendo `WorkspaceShell` como layout pai único (invariante arquitetural), o header passa a flutuar com transparência Liquid Glass (`height: 52px`, sem linha divisória dura quando no topo do scroll) e comporta **apenas 3 zonas limpas**:

```text
+--------------------------------------------------------------------------------------------------+
| [=] Project / Short Title          [     Orin Auto  v     ]          [Voice|Chat] [Avatar] [...] |
+--------------------------------------------------------------------------------------------------+
  Left Zone (Clean Context)          Center Zone (Glass Pill)          Right Zone (Max 2 + Menu)
```

1. **Zona Esquerda — Contexto Enxuto:**
   - Botão discreto de recolher sidebar (quando recolhida) + Breadcrumb limpo (`Project / Inline Editable Title`) com indicador sutil apenas quando em modo `Code`.
   - Abas fixadas (`PinnedSessionTabs`) deixam de espremer o header quando há várias abas: aparecem apenas se o usuário fixar sessões, em formato de pílulas compactas abaixo ou integradas ao switcher rápido `Ctrl+Tab`.
2. **Zona Central — Pílula Seletora Unificada com `Orin Auto` Padrão (Inspirada em `Aura 1.2 ▾`):**
   - Por padrão, já vem pronta em **`Orin Auto ▾`** (`Automático` em `pt-BR`) — roteando de forma transparente perguntas rápidas, raciocínio complexo e leitura de imagens/PDFs sem obrigar pessoas não-técnicas a escolher nomes técnicos de modelos ou níveis de esforço!
   - Na conversa de um Pulse, exibe `Active Pulse ▾` (`Pulse · Main ▾`).
   - Ao clicar (para usuários que quiserem controle fino), abre um popover Liquid Glass limpo contendo: modo `Auto` vs. escolha manual de provedor/modelo, seletor de esforço e indicador consolidado de contexto/cota (`ContextIndicator` + `QuotaRing`, visível fora da pílula apenas como micro-arco sutil acima de 75% de uso).
3. **Zona Direita — Ações Primárias Contextuais + Menu `⋯`:**
   - **No Pulse / Orin Chat (Padrão):** (1) Switch pílula duplo `[ Voice | Chat ]` (`[ Voz | Chat ]`) idêntico à referência visual (alterna suavemente entre conversa em texto e `LiveVoiceStage` com o Orb/Mascote central), (2) `<PulseAvatar size={24} />` (abre o popover rápido de atividade/iniciativas), e (3) Botão `⋯` Liquid Glass.
   - **No Orin Code (`Developer Mode`):** (1) Toggle pílula `Workbench` (`Bancada`, com contador de arquivos alterados/preview ativo), (2) `<PulseAvatar size={24} />`, e (3) Botão `⋯`.
   - **Popover do Menu `⋯` (enxuto e adaptativo):**
     - *Sempre visíveis:* `Move to Project`, `Voice & Audio Settings`, `Conversation Summary` (e `Multi-Agent Scene` / `Tasks` quando houver agentes trabalhando).
     - *Apenas em Developer Mode / Orin Code:* `Version History (Rewind)`, `Open in Orin Code`, `Token & Context Inspector`.

---

## 4. Nova Superfície do Pulse na Web/Desktop (`/pulse`)

O antigo botão `Orin Friend` no topo da `WorkspaceNavigation` dá lugar ao item vivo **Pulse**:
- Exibe o mini `<PulseAvatar />` do Pulse Principal respirando suavemente e uma pílula numérica discreta apenas quando há iniciativas `ready` ou `awaiting_approval`.
- Ao abrir `/pulse`, o usuário encontra um workspace minimalista dividido em:
  1. **Seletor Superior de Pulses em Pílulas Glass:** `[ ● Pulse Principal ]  [ ● KinoBy ]  [ ● Infra ]  [ + Novo ]` + botão rápido de Nível de Autonomia (`Nível 2 · Proativo ▾`) e botão `Conversar / Voz`.
  2. **Hero Vivo + Estado Contextual:** `<PulseAvatar size={88} />` flutuando com resumo humano de 1 linha (*"Acompanhando 3 objetivos ativos · 1 proposta aguarda sua revisão"*).
  3. **Feed de Iniciativas em Cards Liquid Glass:**
     - Filtros suaves em pílulas (`Requer Atenção`, `Em Andamento`, `Descobertas`, `Concluídos`).
     - Cada card mostra claramente: **Título**, **Por que agora** (`why_now`), **Agentes envolvidos**, **Impacto/Custo** e **Ações Diretas** (`Aprovar Worktree`, `Abrir no Code`, `Conversar sobre isso`, `Adiar`, `Não é útil`).
  4. **Painel Lateral / Aba de Objetivos (`pulse_objectives`):**
     - Objetivos sugeridos no topo com confirmação em 1 clique; objetivos ativos ordenáveis por prioridade com slider individual de autonomia.
  5. **Drawer Liquid Glass de Personalização do Pulse** (evolução limpa do `FriendSoulDrawer`):
     - Escolha visual interativa do Mascote/Orb com preview em tempo real, paleta de cores, timbre de voz, sliders simplificados de personalidade (ou edição direta do `SOUL.md`), orçamento e vínculo de canal Discord.

---

## 5. Reconstrução Completa da Tela de Configurações

### 5.1 Fim da Fragmentação Atual
Na `v0.14.2`, o usuário enfrenta **dois sistemas concorrentes**:
- `PreferencesModal.tsx` (modal com 4 abas: Aparência, Geral, Sistema, Sobre);
- `/settings/*` (`sections.ts` com **25 páginas separadas** em 5 grupos, além de redirecionamentos para `/integrations/*` e `/library/*`).

### 5.2 Novo Centro Único de Configurações (`v1.0.0`)
Eliminamos a duplicidade: tanto o atalho `Ctrl+,` quanto o ícone de engrenagem abrem o **Centro de Configurações Unificado** (renderizado como sheet/modal amplo Liquid Glass sobre o workspace ou página dedicada `/settings/:hub`, compartilhando exatamente a mesma árvore de componentes).

As **25 seções antigas** são consolidadas em **apenas 6 Hubs claros**, com **Busca Instantânea no topo** (digitar `"discord"`, `"microfone"`, `"mcp"`, `"api key"` ou `"tema"` filtra e leva direto ao controle exato) e *Progressive Disclosure* (opções avançadas ficam recolhidas em acordeões limpos):

| Novo Hub (`en` Nativo / `pt-BR`) | O que consolida (antigas 25 seções + novidades Zero-Config 1.0) |
| --- | --- |
| **1. General & Appearance** / *Geral & Aparência* | Tema e Cores (`PreferencesModal`), Intensidade do Liquid Glass, **Interface Language (`English` / `Português`)**, **Preferred AI Reply Language (qualquer idioma)**, **Experience Mode (`Standard` / `Developer`)**, Segundo Plano (`background`) e Sobre (`about`). |
| **2. Pulse & Voice** / *Pulse & Voz* | Gestão de Pulses (`Primary + Extras` + Templates de 1 clique), Galeria de Orbs & Mascotes (`characters` + Pulse Avatars), Nível de Proatividade, Ritmo de Atividade & Quiet Hours, Voz ao Vivo/Microfone/TTS multilíngue (`voice`) e Memórias (`memory`). |
| **3. AI & Models** / *IA & Modelos* | Modo `Orin Auto` (padrão pronto de fábrica), Conexão guiada 1-clique de Provedores (`providers`), Uso/Cotas (`quota-effort`), Pesquisa Web (`web-search`) e acordeão *Advanced Models* (`vision`, `media`, `Ollama`, `OmniRoute`). |
| **4. Channels & Mobile** / *Canais & Celular* | **Mobile App (`.apk`)** (pareamento instantâneo por QR Code, download direto, teste de Push), **Discord 2.0** (wizard visual de 3 passos sem IDs manuais) e Dispositivos Conectados / API Keys (`security_devices` & `security_pats`). |
| **5. Capabilities & Extensions** / *Capacidades & Extensões* | Galeria pronta de Capacidades & Conectores 1-clique (`skills` + `mcp` simplificados), Rotinas/Agendamentos em linguagem natural (`schedules`), Plugins (`plugins`) e acordeão *Developer Extensions* (`orchestration`, `agents`, `hooks`, `mcp-scopes`, `output-styles`, `keybindings`). |
| **6. Privacy & Server** / *Privacidade & Servidor* | Permissões (`permissions`), Pastas/Arquivos (`workspace` + `trusted-folders`), Navegador (`browser`) e — para Admins em VPS — **Convidar Pessoas (Links/QRs Mágicos), Pool Compartilhado de IA, Perfis e Saúde do Sandbox** (`users`). |

**Compatibilidade de rotas:** URLs antigas (`/settings/providers`, `/settings/mcp`, `/settings/users`, etc.) redirecionam suavemente (`<Navigate replace />`) para a âncora correspondente dentro dos 6 novos hubs, preservando deep-links existentes.

---

## 6. Coreografia de Transições e Microinterações

- **Transição Chat ↔ Voice Stage:** clicar na pílula `[ Voz | Chat ]` faz o `<PulseAvatar />` viajar suavemente (`layoutId` compartilhado no `motion/react`) do header para o centro do palco de voz, enquanto as mensagens desvanecem com blur progressivo (espelhando a referência `3. Voice Chat` ↔ `4. Chat`).
- **Cards de Aprovação e `/btw`:** entrada com mola suave (`stiffness: 380, damping: 32`) e colapso fluido após decisão aprovada/rejeitada.
- **Composer Cápsula Flutuante:** barra inferior de mensagem redesenhada como cápsula Liquid Glass flutuante sobre gradiente translúcido, com botão `+` limpo à esquerda, seletores enxutos sob demanda e botão circular dedicado de Voz/Envio à direita.
