# Plano técnico: Temas personalizados

- **Especificação:** `docs/superpowers/specs/2026-12-22-temas-personalizados-design.md`
- **Branch:** `feat/temas-personalizados` (worktree `orin-temas`), a partir de `1297db7b`
- **Entrega:** 5 ondas internas, um único lançamento
- **Status:** aprovado pelo Red Team (2 revisores, 3 rodadas); liberado pelo Carlos em 22/12/2026 para as 5 ondas, sem push nem release

## Regras de execução

1. Cada onda segue `implementação -> revisão Red Team -> correção` até `APPROVED`. A próxima só começa depois disso.
2. Implementação por subagentes Gemini 4 Neon (high), com arquivos disjuntos por pacote. Red Team com Sonnet. Nada de Opus em subagentes.
3. Teste que falha primeiro, depois o código.
4. Arquivos compartilhados têm um dono por onda (coluna "Dono"). Outro pacote que precise deles pede a mudança ao dono.
5. Um commit por pacote aprovado. Sem push nem release até o Carlos pedir.
6. Ao iniciar cada onda, trazer `origin/main` por merge e conferir o head do Alembic.

## Gates

Regra do Carlos (22/12/2026): sem suíte completa durante o trabalho. O backend roda sempre só os testes relacionados; o frontend roda uma única suíte completa no fim de cada onda.

**Durante a onda, inclusive nos subagentes e no Red Team:** só os testes dos arquivos alterados.

```bash
cd frontend && npx vitest run --maxWorkers=2 <arquivos de teste relacionados>
.venv/Scripts/python.exe -m pytest <arquivos de teste relacionados> -q -p no:cacheprovider
```

**No fim da onda, uma vez, depois do `APPROVED` do Red Team:**

```bash
cd frontend && npm run typecheck && npm run lint && npx vitest run && npm run build
```

**Só quando a onda toca a área:**

```bash
# backend
.venv/Scripts/python.exe scripts/check_ruff_baseline.py
# rotas
.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider
# migração
.venv/Scripts/python.exe -m alembic heads
# desktop
node --check desktop/electron/main.cjs && cd desktop && npm test
```

Se a suíte do fim da onda falhar, corrigir e repetir só os arquivos que falharam.

`npm run test:visual` saiu dos gates: 67 testes já falham no commit-base (`docs/reports/temas/baseline.md`). A prova visual é o comparador de 1A. Os gates rodam um por vez, para não gerar falhas por sobrecarga.

Falhas que já existam na base são registradas no início da onda 1 e não contam como regressão.

---

## Onda 1: base sem mudança visual

**Preparação:** instalar dependências na worktree, rodar todos os gates e `npm run test:visual`, e registrar o resultado da base em `docs/reports/temas/baseline.md`.

| Pacote | Dono de | Entrega |
|---|---|---|
| 1A Prova de equivalência | `frontend/scripts/css-equivalence.mjs`, `frontend/tests/equivalence/*` | **Principal:** captura no Chromium o estilo computado de todo elemento e pseudo-elemento das telas de fixture, no commit-base e na árvore atual, e lista diferenças. **Auxiliar:** compara declarações com `var()` resolvido, para telas sem fixture |
| 1C Contrato de peças | `src/agentos/themes/contract/parts.json` e a cópia do frontend | Mapa das 18 peças, variantes e estados preservados, classificação dos botões por AST e o teste de guarda |
| 1B Tokens e variáveis de peça | `styles/*.css`, CSS de `features/**` | Raios nos tokens `--orin-r-6` a `--orin-r-16` e pílula; borda de 1px em `--orin-border-w`; cores soltas do shell, chat, Code, configurações e modais em tokens; regras-base das peças lendo `--orin-part-*` com o valor atual como reserva; `!important` removido das regras que atingem peças; definições de `agentos.css:11-34` também em `[data-orin-protected]`; intensidade do vidro também em `[data-orin-protected][data-glass]` |
| 1D Superfícies protegidas | `components/ProtectedSurface.tsx`, `protectedSurfaces.ts`, `styles/protectedSurface.css` e os componentes da lista da seção 10 | Wrapper aplicado e teste de guarda por `type="password"` e chamadas de aprovação |

**Ordem:** 1A e 1C primeiro. Depois 1B e 1D em paralelo; 1D não edita CSS existente.

**Cobertura da captura (1A)**
- Telas: Home, Chat com atividade e aprovações, Code com painel aberto, Pulse, Projetos, Configurações, Biblioteca, modais e onboarding.
- Matriz: 5 temas x 6 acentos na janela de 1440px; preferência `system` em claro e escuro; os 3 níveis de vidro, ambiente desligado, 900px e estados `hover` e `focus` em dark e light com acento violeta.

**Detalhes**
- Os tokens de raio entram no bloco de aliases de `theme.css:656-728`, para também valerem dentro de `ProtectedSurface`.
- Valores 7px e 9px têm token próprio; nada é arredondado.
- `scene.css`, sprites e avatares ficam fora.
- As redefinições locais de tokens, como `.orin-mascot` em `theme.css:611-641`, ficam como estão.
- Atualizar os testes que comparam CSS por texto, em especial `ThemeContext.test.tsx`, `liquidGlassStyles.test.ts` e `chatHeaderStyles.test.ts`, mantendo o que cada um protege.

**Aceite:** zero diferença de estilo computado, salvo exceções listadas uma a uma; superfícies protegidas iguais às atuais nos 5 temas x 6 acentos; cobertura de botões de pelo menos 90% nas telas da seção 5.

---

## Onda 2: motor, armazenamento e tema por modo

| Pacote | Dono de | Entrega |
|---|---|---|
| 2A Contrato e armazenamento | `src/agentos/themes/{models,store,assets,package,presets}.py`, `contract/theme.schema.json` | Validação, escrita atômica com trava entre processos, rascunho, ETag, leitura de presets, imagens com desfoque pré-calculado e luminância, fontes, zip |
| 2B Banco e rotas | migração `0092_user_themes.py`, `persistence/postgres/schema.py`, `api/theme_routes.py`, `gateway.py`, `api/global_events.py`, `test_profile_isolation.py` | Estado ativo, rotas da seção 12.2, inclusive rascunho e presets (sem CSS livre), evento `theme.changed` |
| 2C Compilador | `frontend/src/features/themes/engine/*` | `deriveTokens`, `compileTheme`, contraste e correção. Funções puras |
| 2D Aplicação | `ThemeContext.tsx`, `main.tsx`, `index.html`, `ThemeScopeBridge.tsx`, `ConversationPane.tsx`, `api/themes.ts`, `globalEventsClient.ts`, `OrinActivityCenter.tsx`, `keybindings/catalog.ts` | Folha única, escopo por modo, cache por usuário, tema com erro volta ao embutido e modo seguro |
| 2E Desktop | `desktop/electron/{main,preload}.cjs`, `orin_pc_window.cjs`, `vite-env.d.ts` | IPC `desktop:set-window-theme` |

**Ordem:** 2A e 2C primeiro, 2B depois de 2A, 2D depois de 2B e 2C. 2E em paralelo.

**Detalhes**
- `ThemeContext` aplica atributos em `useLayoutEffect`. `cycleMode` alterna só a variante quando há tema personalizado.
- O modo seguro registra o atalho em `initThemeDom`, antes do React. Conferir conflito em `features/keybindings/catalog.ts` e registrar a ação lá.
- Migração idempotente, com `downgrade` testado e compatível com SQLite.
- Uma referência a tema excluído volta ao embutido e limpa o estado.

**Testes principais**
- **Pacote:** `..`, caminho absoluto, link, `CON.png`, `a.png:x`, duplicata por maiúsculas, bomba de zip, SVG renomeado, hash errado, JSON com campo extra.
- **Isolamento:** B não acessa nem ativa tema de A; mutação sem o cabeçalho recebe 403.
- **Concorrência:** duas gravações simultâneas geram uma vitória e um 409.
- **Modo:** abrir Code sem cache mantém o escopo anterior e depois troca uma única vez; o painel do Orin PC não altera o escopo.
- **Inicialização:** a primeira pintura já usa o fundo do tema; trocar de usuário no mesmo navegador não mostra peças nem imagens do anterior.
- **Tempo real:** publicar, aprovar ou excluir incrementa a revisão; um evento perdido é recuperado ao reconectar e ao focar; a janela `/orin-pc/screen` e Configurações também recebem a troca, sem abrir uma segunda conexão na mesma página.
- **Tema hostil sem CSS:** valores extremos permitidos pelo schema, com todas as superfícies protegidas na tela. Elas continuam visíveis, legíveis e clicáveis. O teste **compara os pixels** da superfície com e sem o ataque, porque um botão coberto por sombra ainda responde ao clique por coordenada. Inclui a sombra do composer sobre o `CodePermissionDock` e, no sentido inverso, os menus do composer abertos com um pedido pendente e com a `ConversationGrantsBar` visível. A onda 4 estende este mesmo teste ao CSS livre.
- **Vitória do tema:** para cada peça e variante, aplicar um valor conhecido e conferir o estilo computado, incluindo que perigo e selecionado continuam distintos.

**Herdado da onda 1 (obrigatório para o 2C e o 2D)**
- **Estados:** o CSS lê só a variável da própria peça e do próprio estado. O compilador emite `-hover`, `-active`, `-focus` e `-disabled` a partir da base, e `button-primary` a partir de `button`, quando o tema não define cada um.
- **Tokens derivados:** o compilador emite `--orin-tint-accent-*` a partir do acento e `--orin-status-danger-*` a partir de `--orin-danger`. No CSS a derivação mudaria os temas embutidos.
- **Moldura:** só aparece com `data-custom-theme` no `<html>` e exige largura e estilo de borda. O compilador emite os dois junto com ela.
- **Estados preservados:** zeram cor, fundo, sombra e moldura da peça, mas não largura e estilo da borda.
- **Atributo no `<html>`:** `data-custom-theme` só existe com tema ativo; é ele que liga a moldura e as superfícies protegidas.
- **Provas prontas para reusar:** `frontend/tests/equivalence/parts-respond.mjs` (base da "Vitória do tema") e `protected-hostile.mjs` (base do "Tema hostil sem CSS"). Falta nelas: foco, `active`, `disabled` e a comparação por pixels.
- Depois de mudar `parts.json`: `node scripts/theme-parts-css.mjs` e copiar o arquivo para `src/agentos/themes/contract/`.

**Aceite:** um tema feito à mão em JSON é importado, aplicado por modo, exportado e reimportado com o mesmo resultado.

---

## Onda 3: editor, peças, imagens e layout

| Pacote | Dono de | Entrega |
|---|---|---|
| 3A Layout | `WorkspaceShell.tsx`, `workspaceShellLayout.css`, `chatHeader.css`, `live.css`, `codeWorkbench.css`, `PaneSplitter.tsx`, regras do shell em `agentos.css`, `pulseToast.css` | Opções da seção 7 por atributos `data-layout-*` e a chave "usar o layout do tema" |
| 3B Galeria | `GeneralHub.tsx`, `features/themes/gallery/*` | Listar, aplicar, por modo, duplicar, importar, exportar e excluir |
| 3C Editor | `features/themes/editor/*` | Painel, abas, rascunho, desfazer, contraste e amostra de estados |
| 3D Inspeção e imagens | `features/themes/inspector/*`, `features/themes/images/*`, `ConversationPane.tsx`, `Home.tsx`, `OrinMascot.tsx` e os estados vazios que recebem imagem | Seleção de peça no app, posições de imagem, véu automático e adesivos |
| 3E Terminal, balões e textos | `AnsiTerminalView.tsx`, `styles/bubbleShapes.css`, `main.tsx` (importação), `i18n/*` | Tema do xterm, os 5 formatos de balão com cauda e textos em todos os idiomas |

**Ordem:** 3A, 3B e 3E em paralelo. 3C e 3D dividem o contrato `ThemeDraftStore`, um cliente das rotas de rascunho da onda 2, definido antes de começarem. A montagem do painel no shell é feita pelo dono de 3A.

**Motor e `ThemeContext.tsx` nesta onda:** 3A é dono de `ThemeContext.tsx` e de `engine/layout.ts`; 3D, de `engine/images.ts`; 3E, de `engine/bubbles.ts`. `engine/index.ts` já sai da onda 2 com os três pontos de extensão.

**Pontos exatos do layout**
- Grid e bordas em `agentos.css:3254-3305`; gaveta em `:694-753`; rewind em `:6886`, cuja variável `--orin-sidebar-width` não existe e será definida.
- `live.css:31-41` com 264/64px literais.
- Reserva dos botões do Windows em `agentos.css:3340-3345` e `chatHeader.css:18`.
- Divisor do Code em `codeWorkbench.css:984` e sinal do arraste em `PaneSplitter.tsx:152,184,279-295`.
- Composer flutuante usa `--orin-composer-offset`, já medido em `ConversationPane.tsx:1200-1225`.
- Avisos ancorados à direita se deslocam pela largura da sidebar.

**Testes principais**
- Playwright em 900, 1120 e 1440px para cada opção de layout e as combinações de sidebar x painel do Code, com verificação de sobreposição dos botões da janela.
- Arraste e setas do divisor nos dois lados.
- O clique de inspeção não aciona a peça clicada.
- axe e navegação por teclado na galeria e no editor.

**Aceite:** uma pessoa cria pela interface, sem CSS, um tema com fundo, balões e sidebar à direita, e o exporta.

---

## Onda 4: CSS livre e IA

| Pacote | Dono de | Entrega |
|---|---|---|
| 4A Filtro | `src/agentos/themes/css_filter.py`, `pyproject.toml`, `uv.lock` | Filtro da seção 9.2 com `tinycss2` |
| 4B Aprovação | `api/theme_routes.py`, `test_profile_isolation.py`, `features/themes/css/*`, `features/themes/editor/*`, `ThemeContext.tsx`, `i18n/*` | Verificar, aprovar por hash, servir e aba CSS |
| 4C Ferramentas | `agentic/tools/orin/themes.py`, `registry.py`, `public_names.py`, `tool_deferral.py`, `themes/palette.py` | As 4 ferramentas e a paleta por imagem |
| 4D Cartão | `agentic/models.py`, `agentic_activity.py`, `api/conversations.ts`, `ThemeProposalCard.tsx`, `ActivityStream.tsx` | `theme_proposal` com prévia, aplicar e editar |

**Ordem:** 4A antes de 4B. 4C em paralelo com 4A. 4D depois de 4C.

**Testes principais**
- **Corpus hostil do filtro:** escapes Unicode (`\75rl`), comentários dentro de tokens, `@import`, `image-set`, `src()`, `url()` externa, `data:`, `--x`, `:has`, aninhamento, `!important`, strings sem fechar, limites excedidos. Teste por propriedades: a saída relida só contém itens da lista.
- **Ataques por ancestral:** animação citando keyframe do app (`session-fade`), borda, fonte, altura de linha, sombra, espaçamento e `text-decoration` extremos no composer e no chat, e `::before`/`::after` como itens de flex; todos recusados ou limitados, com comparação de pixels da superfície.
- **Navegador:** tema hostil ativo com todos os cartões protegidos na tela; conferir caixa, contraste, clique por coordenada e **zero requisição externa**.
- **Ferramentas:** nenhuma consegue aplicar, aprovar ou excluir; `UpdateTheme` nunca altera o tema publicado nem um rascunho de origem `user`, e consegue refinar o próprio rascunho duas vezes seguidas; testes de contrato das ferramentas atualizados.
- **Aprovação:** agente deixa CSS pendente, a pessoa salva só uma cor, e o CSS continua pendente. A prévia do pendente só existe dentro do `iframe`.
- **Herança:** com o filtro desligado de propósito no teste, `text-indent`, `letter-spacing`, `text-shadow` e `-webkit-text-fill-color` num ancestral não apagam o texto da superfície protegida.
- **Foco e contraste:** com CSS livre ativo, o anel de foco e o contraste reforçado das ferramentas continuam visíveis.
- **Hash:** alterar o CSS depois da aprovação faz `/css` responder 404.

**Aceite:** o pedido "faz um tema com essa imagem" gera um cartão, a prévia aparece e nada muda até a pessoa aplicar.

---

## Onda 5: exemplos, qualidade e lançamento

| Pacote | Dono de | Entrega |
|---|---|---|
| 5A Exemplos | `src/agentos/themes/presets/*` | Os 4 temas, com arte original, fontes OFL e licenças |
| 5B Qualidade | `frontend/tests/visual/themes*`, `tests/e2e/themes*` | Contraste AA, axe, desempenho, regressão visual |
| 5C Empacotamento | `packaging/orin.spec`, `tests/test_packaging_hidden_imports.py` | Presets e contratos no executável; `tinycss2` importável |
| 5D Documentação | `docs/THEMES.md`, notas da versão | Guia de criação, formato do pacote, CSS permitido e limites |

**Detalhes**
- Direção de cada exemplo: **Mangá**, papel, retícula, contorno preto e balão com cauda; **Neon**, fundo escuro, cantos cortados e brilho contido; **Pixel**, moldura em 9 fatias e fonte bitmap só em títulos; **Aconchegante**, papel, cantos macios e textura leve.
- Desempenho medido por trace do Chrome numa conversa longa, com e sem tema.
- Teste no executável empacotado: abrir, aplicar cada exemplo, importar, reiniciar e usar o modo seguro.

**Aceite:** todos os critérios da seção 16 da especificação, com evidência por item. O lançamento segue a skill `orin-release` e depende de pedido do Carlos.

---

## Riscos

| Risco | Tratamento |
|---|---|
| Onda 1 altera o visual sem ninguém notar | Comparador de CSS resolvido e testes visuais; exceções listadas |
| Mapa de peças envelhece | Teste de guarda falha com classe nova não classificada |
| Regra atual vence o tema | O tema define variáveis lidas pela própria regra; teste percorre peças e variantes e confere o estilo computado |
| Conflito com outras branches | Hoje nenhuma branch pendente toca CSS ou shell; conferir a cada onda |
| Imagem de fundo pesada | Reencode, limite de 4096px, desfoque pré-calculado no servidor em vez de `filter` |
| Head do Alembic muda na `main` | Renumerar a migração antes do merge |

## Reversão

- Sem tema ativo, o app se comporta como hoje. O modo seguro é a reversão por usuário.
- Cada onda pode ser revertida por commit. O `downgrade` da migração remove só as duas tabelas; os arquivos dos temas permanecem.
