# Prova de Equivalência de CSS (Pacote 1A)

Ferramenta de verificação de equivalência visual por estilo computado (`getComputedStyle`) e resolução estática de `var()` entre o commit-base (`C:/Users/User/Documents/GitHub/Carlos/orin-temas-base/frontend`) e a worktree atual (`C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend`).

Todos os comandos são executados a partir de `C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend`.
As capturas **nunca** devem ser gravadas dentro do repositório — use sempre `C:/tmp/orin-temas/equiv/`.

---

## Captura de referência da base (pronta para reaproveitamento)

A captura completa do commit-base (`1297db7b`, 20 telas × 44 combinações) fica em:

```text
C:/tmp/orin-temas/equiv/BASE
```

Os pacotes 1B e 1D podem capturar apenas a árvore atual e comparar diretamente contra `C:/tmp/orin-temas/equiv/BASE`.

---

## 1. `capture` — Capturar estilos computados no Chromium

```bash
cd C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend

# Captura completa da árvore atual (20 telas x 44 combinações)
node scripts/css-equivalence.mjs capture \
  --root C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend \
  --out C:/tmp/orin-temas/equiv/ATUAL \
  --port 44201

# Retomar captura interrompida (pula telas ja integras em disco)
node scripts/css-equivalence.mjs capture \
  --root C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend \
  --out C:/tmp/orin-temas/equiv/ATUAL \
  --resume \
  --port 44201

# Iteração rápida em subconjunto de telas e matriz reduzida (6 combinações)
node scripts/css-equivalence.mjs capture \
  --root C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend \
  --out C:/tmp/orin-temas/equiv/atual-quick \
  --screens home,chat-activity,code-workbench \
  --quick \
  --port 44202
```

### Opções de `capture`

- `--root <dir>` (obrigatório): caminho da pasta `frontend` da árvore a capturar (`orin-temas-base/frontend` ou `orin-temas/frontend`).
- `--out <arquivo.json | pasta>` (obrigatório): destino da captura (se terminar em `.json`, grava arquivo único; caso contrário, grava pasta com `manifest.json` + `screens/<id>.json`, estilos deduplicados por hash SHA-256).
- `--screens a,b,c` (opcional): filtra por IDs de tela (padrão: todas as 20 telas).
- `--quick` (opcional): matriz reduzida de 6 combinações (`dark/violet` e `light/violet` em 1440px, mais `hover` e `focus-visible` em `dark` e `light`).
- `--set extra` (opcional): captura o conjunto extra (16 combinações) no lugar da matriz completa. Grave em pasta própria (`BASE-EXTRA`, `ATUAL-EXTRA`).
- `--resume` (opcional): em saídas de pasta, valida cada `screens/<id>.json` já gravado (JSON válido, IDs das combinações esperadas e integridade dos hashes de estilo), pula telas íntegras e recaptura apenas as ausentes ou corrompidas. Cada tela e o `manifest.json` são sempre gravados em arquivo temporário e renomeados atomicamente.
- `--port <N>` (opcional): porta própria para o Vite com `--strictPort` (nunca reutiliza servidor já ativo; `4173` é recusada). Sem `--port`, escolhe uma porta livre automaticamente.
- `--inject-css <caminho-ou-css>` (opcional): injeta CSS extra na página capturada (usado nos testes de sensibilidade).

### Telas disponíveis (20)

| ID | Descrição |
|---|---|
| `home` | Home |
| `chat-activity` | Chat com atividade, thought, hooks e propostas Code/MCP/Plugin/Skill |
| `chat-approvals` | Chat com cartões de plano, pergunta ao usuário, workspace trust e reauth MCP |
| `code-workbench` | Code com painel lateral (workbench) aberto e pedido de permissão pendente |
| `pulse` | Pulse |
| `projects` | Projetos (galeria) |
| `project-detail` | Projeto (detalhe) |
| `settings-general` | Configurações — Geral |
| `settings-pulse-voice` | Configurações — Pulse & Voz |
| `settings-ai-models` | Configurações — IA & Modelos |
| `settings-channels-mobile` | Configurações — Canais & Mobile |
| `settings-capabilities` | Configurações — Capacidades |
| `settings-privacy-server` | Configurações — Privacidade & Servidor |
| `library` | Biblioteca |
| `modal-preferences` | Modal — Preferências |
| `modal-plugin-install` | Modal — Instalação de Plugin |
| `modal-session-delete` | Modal — Diálogo de Sessão (Apagar) |
| `popover-quota` | Popover — Cota de Uso |
| `popover-chat-overflow` | Popover — Menu do Cabeçalho da Conversa |
| `onboarding` | Onboarding |

### Matriz completa (44 combinações)

- 5 temas (`dark`, `carbon`, `midnight`, `forest`, `light`) × 6 acentos (`violet`, `sapphire`, `emerald`, `amber`, `rose`, `mono`) em `1440×900` = **30**
- Preferência `system` com `prefers-color-scheme: dark` e `light` (`violet`, `1440×900`) = **2**
- Vidro `subtle` e `vivid` em `dark` e `light` (`violet`, `1440×900`; `standard` já está coberto acima) = **4**
- Ambiente desligado `ambient=off` em `dark` e `light` (`violet`, `1440×900`) = **2**
- Largura `900×900` em `dark/violet` e `light/violet` = **2**
- Estados interativos `:hover` e `:focus-visible` (via CDP `CSS.forcePseudoState`) em `dark/violet` e `light/violet` (`1440×900`) = **4**

### Conjunto extra (16 combinações)

`dark` e `light`, acento `violet`, `1440×900`:

- `data-desktop="true"` (regras da janela do Electron)
- contraste reforçado do chat, balão em barra e os dois juntos
- movimento: `transition-*` e `animation-*` declarados, sem o congelamento e sem redução de movimento
- `:hover`, `:hover` + `:active` e `:focus-within`, lendo o elemento forçado e os descendentes (até 80; acima disso, só o próprio elemento)

### O que continua fora

Barra de rolagem nativa, `::selection`, conteúdo de `<canvas>`, quadros intermediários de animação, larguras além de 1440 e 900 e telas fora das 20. Para as classes que não aparecem nas telas, use `static`.

### Garantias

- Sobe Vite da árvore `--root` com `--strictPort` e `VITE_AUTH_MODE=''` e sempre encerra servidor e Chromium (inclusive em erro).
- Usa os mesmos mocks determinísticos da worktree atual para ambas as árvores.
- Identidade por caminho estrutural + tag + classes ordenadas: atributos novos como `data-orin-protected` **não** geram diferença.
- Captura `getComputedStyle` de todos os elementos e de `::before`, `::after`, `::placeholder` e `::marker` quando presentes.

---

## 2. `diff` — Comparar duas capturas

```bash
node scripts/css-equivalence.mjs diff \
  C:/tmp/orin-temas/equiv/BASE \
  C:/tmp/orin-temas/equiv/ATUAL

# Com lista explícita de exceções e relatório JSON
node scripts/css-equivalence.mjs diff \
  C:/tmp/orin-temas/equiv/BASE \
  C:/tmp/orin-temas/equiv/ATUAL \
  --allow C:/tmp/orin-temas/equiv/allow.json \
  --out C:/tmp/orin-temas/equiv/diff-report.json

# Só algumas telas, inclusive de uma captura interrompida (sem manifest.json)
node scripts/css-equivalence.mjs diff \
  C:/tmp/orin-temas/equiv/BASE \
  C:/tmp/orin-temas/equiv/ATUAL \
  --screens home,pulse
```

- Sai com código **0** se não houver diferenças não permitidas.
- Sai com código **1** se houver qualquer diferença de estilo fora de `--allow`, tela presente em apenas um lado, combinação ausente ou divergência na estrutura do DOM.
- Formato de `--allow <json>`: array de regras (ou `{ "exceptions": [...] }`) com campos opcionais, texto exato, `*` ou `/regex/flags`: `screen`, `combination`, `element`, `pseudo`, `property`, `before`, `after`, `reason`.

---

## 3. `static` — Comparação estática com `var()` resolvido por tema

Auxiliar para folhas CSS de telas sem fixture de navegador. Resolve cadeias `var(--token, fallback)` por contexto de tema/acento/vidro usando PostCSS:

```bash
node scripts/css-equivalence.mjs static \
  C:/Users/User/Documents/GitHub/Carlos/orin-temas-base/frontend/src \
  C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend/src \
  --out C:/tmp/orin-temas/equiv/static-report.json
```

Aceita tanto arquivos `.css` individuais quanto pastas inteiras (varre recursivamente todos os `.css` da pasta). Sai com código `1` se houver diferenças.

---

## 4. `coverage` — Cobertura de `<button>` visíveis contra `parts.json`

```bash
node scripts/css-equivalence.mjs coverage \
  --root C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend \
  --parts C:/Users/User/Documents/GitHub/Carlos/orin-temas/frontend/src/features/themes/contract/parts.json \
  --out C:/tmp/orin-temas/equiv/coverage.json
```

- Conta todos os `<button>` visíveis nas 20 telas (ou no subconjunto passado em `--screens`).
- Classifica contra `parts` (incluindo `variants.*.selectors`), `neutral` e `protected` do `parts.json` v1:
  - `protected` (botão que casa diretamente, está dentro de um seletor protegido ou dentro de `[data-orin-protected]`) é **removido do denominador** (`elegíveis = total - protegidos`).
  - `neutral` conta como **classificado**, exibido separadamente de `parts`.
  - Lista por tela e no total todos os botões que ficaram de fora do mapa.

---

## Testes da ferramenta

```bash
# Testes unitários (hash, identidade, matriz, diff, static, coverage)
npx vitest run tests/equivalence/cssEquivalence.test.ts --maxWorkers=1

# Verificação em navegador (atributos in-place vs reload, data-orin-protected, sensibilidade)
node tests/equivalence/verify-browser-criteria.mjs \
  --root C:/Users/User/Documents/GitHub/Carlos/orin-temas-base/frontend
```

---

## Provas com tema ativo

A equivalência só garante que **sem tema** nada mudou. Estas duas provas cobrem o outro lado e não precisam de servidor:

```bash
# Todo seletor de parts.json obedece às variáveis da própria peça, em claro, escuro e hover
node tests/equivalence/parts-respond.mjs

# Nenhuma superfície protegida muda sob um tema hostil
node tests/equivalence/protected-hostile.mjs
```

- `parts-respond` monta cada seletor com as classes que o TSX usa junto e dentro dos ancestrais citados no CSS. Em uma falha, `--json <arquivo>` mostra a regra que venceu (`winner`).
- `src/styles/themeParts.css` é gerado: depois de mexer em `parts.json`, rode `node scripts/theme-parts-css.mjs`.

## Cuidado com `--resume`

A retomada confere a integridade do arquivo, não o CSS de origem. Depois de mudar qualquer fonte, apague a pasta de saída antes de capturar; senão, telas antigas entram na comparação.
