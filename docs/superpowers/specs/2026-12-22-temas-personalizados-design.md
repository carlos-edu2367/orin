# Especificação: Temas personalizados

- **Data:** 2026-12-22
- **Base:** `origin/main` em `1297db7b` (1.5.6); worktree `orin-temas`, branch `feat/temas-personalizados`
- **Status:** aprovada pelo Red Team (2 revisores, 3 rodadas); liberada pelo Carlos em 22/12/2026
- **Plano:** `docs/superpowers/plans/2026-12-22-temas-personalizados.md`

## 1. Objetivo

A pessoa cria, edita, aplica, exporta e importa temas que mudam cores, fontes, forma das peças (botões, bordas, balões), imagens e layout por regiões. O app pode ficar com cara de anime sem perder uso, legibilidade nem segurança.

### Decisões do Carlos (22/12/2026)

| Tema | Decisão |
|---|---|
| Escopo | Cores, imagens, peças e layout num só lançamento |
| Layout | Regiões com opções prontas; nada de arrastar livremente |
| CSS livre | Permitido; o importado é filtrado e só ativa após aprovação |
| Criação | Editor visual e IA |
| Alcance | Tema geral e temas opcionais para Chat, Code e Pulse |
| Exemplos | Anime/mangá, Cyberpunk neon, Pixel/retrô, Aconchegante |

### Fora do escopo

Arrastar elementos, widgets, galeria online, fundo em vídeo ou imagem animada, som, tema por projeto, app mobile, recolorir os sprites da Cena e os avatares do Pulse, inclusão dos temas no backup do servidor (o backup atual copia só o SQLite e também não leva os personagens da Cena).

## 2. Fatos do código que moldam o desenho

1. `theme.css` já centraliza os tokens. Restam 614 cores soltas em CSS, 412 delas em `agentos.css`.
2. 81% dos `border-radius` literais cabem em 9 valores. Não há componente `Button`: são cerca de 1.016 botões em 250 classes.
3. Há cerca de 180 seletores presos a `[data-theme="light"]` ou `system`. Um valor novo de `data-theme` não ativaria nenhum.
4. Os CSS não usam `@layer`. Uma folha em layer perderia para todo o resto.
5. O modo da conversa só é conhecido depois do fetch (`ConversationPane.tsx:263,378-384`).
6. Não existe CSP na SPA. O filtro de CSS é a barreira contra carga externa.
7. O loopback vira `local-user` sem CSRF (`api/security.py:234-247`). Um agente com Bash consegue chamar qualquer rota local.
8. Não existe um ponto único para os cartões de permissão; são cerca de 20 componentes.
9. O frontend não carrega nenhuma fonte; hoje depende das instaladas na máquina.

## 3. Modelo do tema

### 3.1 Pacote

```text
meu-tema.orintheme          (zip)
  theme.json                obrigatório
  theme.css                 opcional, CSS livre
  assets/<sha256>.<ext>     png, webp, jpg, woff2
  LICENSES/<nome>.txt       opcional
```

### 3.2 `theme.json` (schema v1, campos desconhecidos são recusados)

| Campo | Conteúdo |
|---|---|
| `schemaVersion` | `1` |
| `name`, `author`, `version`, `description` | Texto simples com limite; nunca interpretado como HTML ou Markdown |
| `variants.dark`, `variants.light` | Pelo menos uma. Cada uma tem `palette` (sementes) e `tokens` (ajustes finos) |
| `typography` | Família da interface e do código: pilha do sistema ou asset do pacote. **Não há escala de tamanho:** cerca de 1.500 declarações usam px, e o tamanho do texto é preferência da pessoa |
| `shape` | Multiplicador de raio (0 a 2, age nos tokens `--orin-r-*` e `--radius*`), largura de borda (0 a 4px, age em `--orin-border-w`) e intensidade do vidro (age nos tokens `--orin-glass-*`) |
| `parts` | Ajustes por peça (seção 5) |
| `images` | Imagem por posição (seção 6) |
| `layout` | Opções por região (seção 7) |
| `terminal` | 16 cores ANSI, fundo, texto e cursor; opcional, derivado da paleta |

Todo valor é número com faixa, enum, cor validada (`#rgb`, `#rrggbb`, `#rrggbbaa`), referência a um token da variante em uso (`token:--orin-accent`, só nomes de `tokens.json`) ou referência `asset:<sha256>`. A referência a token existe porque `parts`, `images` e `terminal` valem para as duas variantes. Nenhuma string do JSON vira CSS sem passar por serialização tipada.

**Fonte única:** `src/agentos/themes/contract/theme.schema.json`, `tokens.json` e `parts.json`. O frontend usa uma cópia em `frontend/src/features/themes/contract/`, e um teste falha se as duas diferirem.

### 3.3 Paleta

As sementes são fundo, superfície, texto e acento. Uma função pura (`deriveTokens`) calcula em OKLCH todos os tokens `--orin-*` de cor de `theme.css`. `tokens` sobrescreve qualquer um deles. Os tokens do QR Code não podem ser alterados.

## 4. Como o tema é aplicado

1. `data-theme` continua `dark` ou `light`, conforme a variante. Assim, as regras existentes de tema claro continuam valendo.
2. O `<html>` recebe `data-custom-theme="<id>"` e `data-theme-scope="general|chat|code|pulse"`.
3. `compileTheme(theme, variant, scope)` gera uma folha única em `<style id="orin-custom-theme">`, no `<head>` depois de todos os CSS do app. **Ela só define variáveis**, em `html[data-custom-theme][data-custom-theme][data-custom-theme]`, o que vence os blocos de acento de `theme.css` (0,2,0):
   - tokens de cor, raio, borda, vidro, `--mono` e `--radius*`;
   - variáveis das peças, `--orin-part-<peça>-<ajuste>` (seção 5);
   - variáveis das imagens (seção 6).
   As exceções são `@font-face`, com família gerada `orin-theme-<hash>`, e os formatos de balão, que são CSS fixo do app ligado por `data-bubble-shape`.
4. O CSS livre vem do backend já filtrado, num `<link>` logo depois dela. É a única parte que disputa especificidade (seção 9.2).
5. **Se só houver uma variante,** ela vale sempre. Se houver as duas, segue a preferência clara/escura/sistema da pessoa.
6. Nenhum tema ativo significa comportamento idêntico ao atual: sem folha, sem atributo, preferências atuais intactas.

### Precedência

preferências de acessibilidade da pessoa > superfícies protegidas > CSS livre aprovado > peças > tokens do tema > tema embutido.

Tamanho da fonte do chat, contraste das ferramentas e "reduzir movimento" são sempre da pessoa.

## 5. Peças

`parts.json` mapeia um nome público e estável para os seletores internos:

```json
{ "button": { "selectors": [".button", ".ghost-button", ".orin-glass-button"], "properties": ["background", "color", "radius", "border", "shadow", "frame"] } }
```

- **Peças da v1:** `app`, `sidebar`, `header`, `composer`, `button`, `button-primary`, `icon-button`, `tab`, `chip`, `badge`, `card`, `field`, `modal`, `popover`, `bubble-user`, `bubble-assistant`, `code-block`, `tool-card`.
- **Por que um mapa e não um atributo no JSX:** evita editar 259 arquivos, mantém o contrato num só lugar e permite renomear classes sem quebrar temas.
- **Como a peça muda:** a regra-base de cada seletor do mapa passa a ler a variável com o valor atual como reserva, por exemplo `background: var(--orin-part-button-bg, var(--raised))`. Sem tema, a variável não existe e nada muda. O CSS lê só a variável da própria peça/estado, com o valor original como reserva; toda herança (estados `-hover`, `-active`, `-focus` e `-disabled` a partir da base, e `button-primary` a partir de `button`) é emitida pelo compilador na onda 2.
- **Propriedade que o componente não declara:** `styles/themeParts.css`, gerado de `parts.json`, lê a variável com especificidade mínima e o valor inicial como reserva. A moldura só existe com tema ativo (`html[data-custom-theme]`), porque `border: ...` zera `border-image`. `tests/equivalence/parts-respond.mjs` prova no Chromium que todo seletor do mapa responde.
- **Variantes e estados preservados:** `--danger`, `is-active`, `aria-pressed` e `disabled` têm regras próprias, que continuam vencendo a base. Cada uma lê a sua variável quando o tema puder alterá-la. O tema não apaga o vermelho de perigo nem a marca de selecionado: a cor de perigo só muda pelo token `--orin-danger`, com contraste verificado.
- **`!important`:** as regras do tema claro em `agentos.css:9553-9574` e as demais que atingem peças do mapa passam a ler as mesmas variáveis e perdem o `!important`.
- **Guarda:** um teste falha se um seletor do mapa não existir mais no código, ou se um `<button>` novo não estiver classificado. A contagem é por AST. Botões sem classe ou com classe dinâmica entram por arquivo numa lista de exceções com contagem fixa, que só pode diminuir.
- **Botões neutros:** interruptores, cabeçalhos de sanfona, linhas de menu e de lista, links e amostras de cor são `<button>` no HTML, mas não têm aparência de botão. Ficam no campo `neutral` do `parts.json`: seguem os tokens de cor, raio e borda do tema e nunca recebem fundo, sombra ou moldura de peça. Nas amostras de cor, o fundo é a própria informação.
- **Cobertura:** pelo menos 90% dos botões visíveis em Home, Chat, Code, Pulse, Projetos e Configurações, fora os protegidos, estão classificados como peça ou neutro, medido no navegador. O relatório mostra os dois números separados e lista o restante como exceção.
- **Ajustes por peça:** fundo (cor, gradiente de até 4 paradas, textura), texto, raio, borda (cor, largura, estilo), sombra (de 0 a 3, limitadas), moldura por imagem (`border-image` com fatias validadas e sem `outset`) e estados `hover`, `active`, `focus` e `disabled`.
- **Balões:** formatos `rounded`, `square`, `cut`, `manga` e `pixel`, com ou sem cauda. O estilo "barra" continua sendo preferência da pessoa e, quando ativo, desliga o formato, não as cores. A sombra da peça não aparece nos balões com cauda, `cut` e `pixel`, porque o contorno é recortado (`clip-path`); neles a borda também é sempre contínua.
- **Foco:** o anel de foco pode mudar de cor, mas nunca sumir. Ele segue os tokens `--orin-border-focus` e `--orin-accent`; por isso o estado `focus` de um campo aceita só fundo e texto.
- **Estados que o componente não declara:** com tema ativo, `themeParts.css` troca no próprio elemento o valor da variável que o componente já lê (`--orin-part-button-bg: var(--orin-part-button-bg-active)`). A regra tem especificidade zero: perde para quem zera a variável (perigo, selecionado, superfície protegida) e, onde a variável não existe, vale o original. O compilador emite sempre todos os estados da peça e, em `card` e `tool-card`, também `-rest`, o valor de repouso de uma peça dentro de outra. Os estados aceitos por peça estão em `theme.schema.json`.

## 6. Imagens

- **Posições:** `app-background`, `chat-background`, `sidebar-background`, `home-hero`, `mascot`, `assistant-avatar`, `sticker-top-right`, `sticker-bottom-right`, `empty-state`.
- **Controles:** encaixe, posição, repetição, opacidade, desfoque, véu (cor e força) e, nos adesivos, tamanho máximo.
- **Adesivos** ficam atrás do conteúdo, com `pointer-events: none` e `aria-hidden`, e somem abaixo de 900px.
- **Tratamento no servidor:** a imagem é validada pelo Pillow, reencodada em WebP ou PNG sem metadados e nomeada pelo hash. SVG e imagem animada são recusados.
- **Legibilidade:** o servidor mede a luminância (percentis 5 e 95) e o editor calcula o véu mínimo a partir dela.

## 7. Layout

| Região | Opções | Quem define |
|---|---|---|
| Sidebar, lado | esquerda, direita | tema geral |
| Sidebar, estilo | encaixada, flutuante | tema geral |
| Sidebar, estado inicial | aberta, recolhida | tema geral; o clique da pessoa vence depois |
| Cabeçalho | normal (52px), compacto (40px) | tema geral |
| Densidade | compacta, normal, confortável | tema geral |
| Composer | encaixado, flutuante; largura estreita, larga, total | tema do modo |
| Painel do Code | direita, esquerda | tema do Code |

- **"Usar o layout do tema"** é uma chave da pessoa. Desligada, vale o layout atual e a preferência de largura do chat.
- **Sidebar flutuante** continua ocupando a sua coluna do grid; o efeito vem de margem, raio e sombra. Isso evita conflito de empilhamento com os modais.
- **Sidebar à direita** reserva 40px de topo arrastável para os botões do Windows. O cabeçalho mantém a reserva quando a sidebar está recolhida.
- **Até 900px** o app usa a gaveta atual, no lado escolhido, e ignora as demais opções.
- **Ordem de tabulação:** a ordem no DOM não muda.

## 8. Tema por modo

- O escopo sai da rota quando ela basta: `/pulse*` é `pulse`; as rotas de conversa seguem o item abaixo; **qualquer outra rota é `general`** (Home, Projetos, Biblioteca, Memória, Integrações, Agendamentos, Pipelines, Configurações, login, onboarding e Orin PC).
- Em `/chats/:id` e `/projects/:id/chats/:id`, com ou sem `/overview`, usa-se um cache `id -> modo`. Sem cache, **mantém-se o escopo anterior** até a conversa carregar. `friend` equivale a `pulse`.
- `ConversationPane` em `variant="panel"` nunca altera o escopo.
- Cores, imagens e peças seguem o escopo em toda a janela. Sidebar, cabeçalho e densidade não mudam de posição ou medida.
- **Clarão inicial, em duas etapas:**
  1. Um script curto no `index.html` lê do `localStorage` só a variante e a cor de fundo e as aplica antes do bundle.
  2. O resultado compilado (até 64 KB por escopo) é usado depois que a sessão confirma o usuário.
- **Vários usuários no mesmo navegador:** o cache guarda o id do usuário. Ele é descartado se o id for outro, no logout e quando `/active` voltar sem tema. Exceção declarada: se a sessão expirar sem logout, a etapa 1 pode mostrar por um instante a variante e a cor de fundo do usuário anterior, nunca peças nem imagens.

## 9. CSS livre

### 9.1 Linguagem

A pessoa escreve seletores com nomes públicos: `orin-button:hover { border-radius: 4px }`. O servidor traduz para os seletores internos.

### 9.2 Filtro (servidor, `tinycss2`)

O filtro lê a árvore, mantém só o permitido e **gera um CSS novo** a partir dela. O texto original nunca é servido como folha ativa.

- **Princípio:** os pedidos de permissão ficam **dentro** de peças estilizáveis (o composer e a atividade do chat). Portanto, nenhuma propriedade permitida pode esconder, deslocar ou cobrir descendentes, mesmo aplicada a um ancestral.
- **Seletores:** só `orin-<peça>`, descendência entre peças, `:hover`, `:active`, `:focus-visible`, `:disabled`, `::before` e `::after`. Sem classes, ids, atributos, `*`, `:has`, `:is`, `:not`, `html` ou `body`. A tradução exclui as variantes de perigo, selecionado e desabilitado da peça, salvo quando o estado é citado.
- **Propriedades com faixa numérica:**

| Grupo | Permitido |
|---|---|
| Cor e fundo | `color`, `background-color`, `background-image` (até 4 camadas), posição, tamanho e repetição |
| Borda | cor, estilo, largura de 0 a 8px, raio de 0 a 64px, `border-image` com `outset` 0 |
| Sombra | até 3 por regra; alcance para fora (deslocamento + desfoque + expansão) de até 24px no total |
| Espaço | `padding` de 0 a 24px |
| Texto | `font-weight`, `font-style`, `text-transform`, `text-shadow` de até 8px, `letter-spacing` de -0,02em a 0,1em |
| Movimento | `transition` das propriedades acima, até 1s; `animation` |

- **Proibido por não constar na lista:** `position`, `display`, `visibility`, `opacity`, `transform`, `filter`, `clip-path`, `mask`, `z-index`, `pointer-events`, dimensões, `margin`, `font-size`, `line-height`, `text-indent`, `text-decoration` (propaga-se aos descendentes sem ser herança), `outline`, `overflow`, `cursor`, `all`, `!important` e qualquer `--variável`.
- **Valores:** só px, em, % (em fundo) e números. Palavras como `inherit` e `unset` são recusadas.
- **`content`:** só string vazia.
- **Funções:** só as de cor, gradientes e `url("asset:<sha256>")`, reescrita para a rota do próprio tema. Sem `calc`, `var`, `env` e `attr`.
- **Animação:** só cita `@keyframes` **definidos no mesmo CSS**; nome desconhecido, inclusive os do app, derruba a declaração. Os keyframes aceitam apenas cor, fundo, cor de borda e sombra. Duração mínima de 1s, desligada por "reduzir movimento".
- **Limites:** 128 KB e 500 regras. Os mesmos limites numéricos valem para `parts` no `theme.json`.
- **Especificidade:** o seletor traduzido repete `[data-custom-theme]` até superar o maior valor medido nas regras do app que atingem peças (medido em 1C: 0,6,1, em `comfortUi.css:100`, a barra de `bubble-user`). O teste de guarda recalcula esse máximo.
- **Foco e contraste reforçado:** o servidor acrescenta ao final regras fixas que restauram o anel em `:focus-visible` e os valores de `data-chat-contrast="enhanced"` em `tool-card`. O CSS livre não os vence.
- Tudo que sair é listado para a pessoa, com linha e motivo.

### 9.3 Aprovação

- CSS importado ou criado pelo agente fica **pendente**. O resto do tema funciona sem ele.
- A tela mostra peças afetadas, trechos removidos e prévia. A prévia usa o CSS já filtrado, devolvido por `css/check`, e roda numa amostra em `iframe` com `sandbox="allow-same-origin"`, sem `allow-scripts`, para que as imagens do tema carreguem. **CSS pendente nunca é aplicado ao app real.** A aprovação vale para o SHA-256 daquele CSS; qualquer mudança volta a pendente.
- **Salvar e Aplicar nunca aprovam.** A única aprovação é o clique no diálogo de aprovação, que envia o hash do texto exibido; quando o tema publicado tem CSS pendente, Salvar, Aplicar e "Publicar e fechar" abrem esse diálogo (uma vez por hash naquela abertura do editor).

### 9.4 Limite declarado

A aprovação protege contra pacotes de terceiros. **Ela não impede um agente local com Bash**, que já tem acesso às rotas e aos arquivos do usuário. Por isso o filtro roda sempre ao servir, aprovado ou não: burlar a aprovação não libera CSS perigoso.

## 10. Superfícies protegidas

`<ProtectedSurface>` envolve pedidos de permissão, aprovações, perguntas do agente, segredos, login, a tela de erro, a aprovação de CSS e o aviso de modo seguro.

- **Sem tema personalizado,** só marca `data-orin-protected`. Não define tema nem acento e não muda o visual.
- **Com tema personalizado,** recebe também `data-theme` (`dark` ou `light`, a variante em uso) e `data-accent` com o acento salvo pela pessoa. Isso redefine os tokens de cor naquela subárvore, porque os blocos de `theme.css` usam seletores de atributo.
- **Cores do tema (23/12/2026, pedido do Carlos):** o compilador emite também um bloco para `[data-orin-protected][data-theme]`, para a superfície não destoar do app. Ele sai **só das quatro sementes da paleta**, sempre com contraste corrigido, mais raio e largura de borda; `tokens`, peças e imagens não entram. Se a paleta não alcançar o contraste mínimo, nada é emitido e vale o visual do Orin. Fonte de arquivo só entra nos exemplos do Orin, porque uma fonte de terceiros pode desenhar outra palavra.
- **Tokens definidos só em `:root`** (`agentos.css:11-34`: aliases, `--mono`, `--radius*` e `--ease`) são calculados na raiz e herdados já com as cores do tema. O seletor dessas definições passa a ser `:root, [data-orin-protected]`, para recalculá-los ali.
- **Tokens de vidro** (`liquidGlass.css:9-138`) **não** entram nessa duplicação: eles têm blocos por `data-theme` e por `html[data-glass]`, e repeti-los mudaria o visual sem tema. Com tema personalizado, a superfície recebe também `data-glass`, e os blocos de intensidade passam a aceitar `[data-orin-protected][data-glass]`.
- As variáveis `--orin-part-*` e de imagem recebem `initial` na superfície protegida.
- **Ainda com tema personalizado,** tem fundo opaco, `isolation: isolate`, `position: relative` e `z-index: 1`, para pintar acima da sombra de peças vizinhas, como a do composer. Cada propriedade é tratada à parte: quem já tem `position` mantém a sua, e `z-index: 1` entra sempre que o valor atual for `auto`. Também redefine **todas** as propriedades herdadas de texto: `color`, `-webkit-text-fill-color`, `font`, `letter-spacing`, `word-spacing`, `line-height`, `text-indent`, `text-transform`, `text-shadow`, `text-align`, `white-space`, `visibility` e `cursor`. O filtro já recusa a maioria; esta é a segunda barreira.
- Todo seletor do CSS livre exclui `[data-orin-protected]` e seus descendentes.
- **Rodapé da conversa:** a proteção vai no filho direto de `.chat__foot` (por exemplo, `.code-perm-dock-wrap`), porque esses filhos criam o próprio contexto de empilhamento (`agentos.css:1362-1364`).
- **Menus do composer:** com um menu de comandos ou de arquivos aberto, o composer sobe acima das superfícies do rodapé, e a sombra dele definida pelo tema é desligada nesse estado.
- **Diálogos:** a proteção vai no painel interno, nunca no fundo nem num wrapper externo. Um contexto de empilhamento em volta prenderia o `z-index` deles (`agentos.css:2135`).
- **Imitação:** imagens de fundo podem parecer um cartão, mas não recebem clique. Os cartões reais mostram um selo fixo do Orin que o tema não altera.
- **Lista das superfícies** (`protectedSurfaces.ts`, a fonte do teste):
  - Conversa: `ToolPermissionCard`, `CodePermissionDock`, `ConversationGrantsBar`, `McpApprovalCard`, `McpReauth`, `PlanApprovalCard`, `PluginApprovalCard`, `SkillProposalCard`, `WorkspaceTrustCard`, `BrowserHandoffCard`, `CodeSessionProposalCard`, `AuthorityAction`, `UserQuestion` e as aprovações de `PulseProactiveMessageExtras`.
  - Cena e central: `ScenePendingCards` e o painel do `OrinActivityCenter`, que aprova direto na lista (`:1671-1701`).
  - Modo de permissão: o seletor do `Composer` (`:1105-1123`) e o do `SessionContextPopover`.
  - Diálogos: `McpFromRepoDialog`, `PluginInstallDialog` e `PipelineRunForm`.
  - Sessão e sistema: telas de `features/auth`, `AppErrorBoundary`, aprovação de CSS e aviso de modo seguro.
  - Segredos: os formulários com `type="password"` em providers, MCP, Discord, Orin PC, onboarding e acesso remoto.
- **Guarda:** um teste falha se um arquivo novo tiver `type="password"` ou chamar uma API de aprovação sem estar na lista ou nas exceções justificadas.
- Um teste de navegador ativa um tema hostil e confere que cada superfície continua visível, legível e clicável, inclusive com ataques aplicados aos ancestrais.

**Ações destrutivas:** ficam protegidas as que apagam trabalho sem volta: descartar uma worktree, restaurar arquivos sem cópia e confirmar a reversão de um turno. Apagar sessão, agente ou item de lista segue o tema, com a cor de perigo do token `--orin-danger`. A autonomia padrão do Modo Code também é protegida, como os demais seletores de permissão.

## 11. Legibilidade e saída de emergência

- **Contraste:** pares texto/superfície precisam de 4,5:1; ícones e bordas de campo, 3:1. O editor avisa e oferece correção em um clique. Um tema importado é corrigido na aplicação, sem alterar o arquivo. A pessoa pode manter um contraste baixo num tema próprio, com aviso.
- **Modo seguro:** `Ctrl+Alt+Shift+0` (lido por `event.code === 'Digit0'`) ou `?theme=safe` desliga o tema na hora, sem depender do React. Um aviso protegido oferece reativar, editar ou voltar ao padrão.
- **Tema com erro** (arquivo ausente, schema inválido, falha ao compilar): o app usa o embutido e avisa uma vez.

## 12. Backend

### 12.1 Armazenamento

- **Arquivos:** `user_root(uid)/themes/<theme_id>/` com `theme.json`, `theme.css`, `assets/` e, quando houver, `draft/` com `theme.json`, `theme.css` e `meta.json` (`base_etag` e `origin`: `user` ou `agent`). Assets são compartilhados entre os dois e só são removidos quando nenhum os cita. A remoção só acontece quando falta espaço no limite do tema, do mais antigo para o mais novo, para o desfazer do editor continuar funcionando. Escrita atômica e trava entre processos (`file_lock.py`). JSON corrompido gera erro; nunca vira estado vazio.
- **Banco, migração `0092_user_themes`:**
  - `user_theme_state`: `user_id` (PK), `general_ref`, `chat_ref`, `code_ref`, `pulse_ref`, `use_theme_layout`, `revision`, `updated_at`;
  - `user_theme_css_approvals`: `user_id`, `theme_id`, `css_sha256`, `approved_at` (PK composta).
- **Versões:** o ETag de um tema é o hash do conteúdo publicado; o do rascunho, o hash do rascunho. Publicar, excluir, aprovar CSS e mudar a escolha ativa incrementam `user_theme_state.revision`.
- **Ordem de gravação:** primeiro o arquivo, sob trava, depois o banco. `GET /active` sempre devolve os ETags calculados dos temas referenciados, e o cliente recarrega quando algum difere do que tem. Assim, uma falha do banco depois da gravação do arquivo não deixa janelas desatualizadas.
- **Referências:** `builtin:<modo>`, `preset:<slug>`, `custom:<id>` ou nulo. Nulo no geral mantém as preferências atuais; nulo num modo herda o geral.
- **Presets:** `src/agentos/themes/presets/<slug>/`, somente leitura e sem CSS livre. Editar cria uma cópia.

### 12.2 Rotas

| Rota | Classe de isolamento |
|---|---|
| `GET /v1/themes` | LISTING |
| `POST /v1/themes`, `POST /v1/themes/import` | CREATE |
| `GET/PUT/DELETE /v1/themes/{theme_id}` | OWNED |
| `POST /v1/themes/{theme_id}/assets` | OWNED |
| `GET /v1/themes/{theme_id}/assets/{asset_name}` | OWNED |
| `GET /v1/themes/{theme_id}/css` | OWNED |
| `POST /v1/themes/{theme_id}/css/check`, `POST .../css/approve` | OWNED |
| `GET /v1/themes/{theme_id}/export` | OWNED |
| `GET/PUT/DELETE /v1/themes/{theme_id}/draft`, `POST .../draft/publish` | OWNED |
| `GET /v1/theme-presets`, `GET /v1/theme-presets/{slug}`, `GET .../assets/{asset_name}` | INSTANCE |
| `GET/PUT /v1/themes/active` | SCOPED |

- `/active` e `/import` são registradas antes de `/{theme_id}`.
- `PUT` e `publish` exigem `If-Match` com o ETag; conflito devolve 409.
- **Toda mutação exige o cabeçalho `X-Orin-Theme-Client: 1`.** Como não há CORS liberado, outro site não consegue enviá-lo.
- Assets saem com content-type do formato validado, `nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, `Cross-Origin-Resource-Policy: same-origin` e cache privado imutável.
- `/css` só devolve conteúdo filtrado e aprovado para o hash atual; senão, 404.

#### Formato das respostas

```jsonc
// GET /v1/themes
{ "themes": [Resumo], "presets": [Resumo], "limits": { "themes": 100 } }
// Resumo
{ "id": "<id ou slug>", "ref": "custom:<id>", "name": "", "author": "", "description": "", "variants": ["dark"],
  "preview": { "dark": { "background": "#", "surface": "#", "text": "#", "accent": "#" } },
  "etag": "<sha256>", "updated_at": "<ISO>", "has_draft": false, "css": "none|pending|approved" }
// GET /v1/themes/{id} (Tema) e GET /v1/theme-presets/{slug}
{ ...Resumo, "theme": { /* theme.json */ }, "assets": { "<sha256>": Asset },
  "css_sha256": null, "draft": null | { "etag": "", "origin": "user|agent", "base_etag": "" } }
// Asset
{ "name": "<sha256>.webp", "kind": "image|font", "bytes": 1, "width": 1, "height": 1, "luma": { "p5": 0, "p95": 1 } }
// GET/PUT /v1/themes/{id}/draft
{ "theme": {}, "css": "<texto ou vazio>", "etag": "", "origin": "user", "base_etag": "", "assets": {} }
// GET /v1/themes/active
{ "revision": 3, "use_theme_layout": true,
  "refs": { "general": null, "chat": "custom:<id>", "code": null, "pulse": null },
  "themes": { "custom:<id>": Tema }, "missing": ["custom:<id excluído>"] }
// PUT /v1/themes/active: { "refs": { "chat": "custom:<id>" }, "use_theme_layout": true }. Só muda o que veio.
// Erro: { "error": { "code": "theme_conflict", "message": "", "problems": [ { "path": "parts.button.radius", "message": "" } ] } }
```

- O ETag vai no corpo e no cabeçalho `ETag: "<sha256>"`; `If-Match` aceita o mesmo valor entre aspas.
- Imagem, fonte e pacote sobem como corpo binário cru; `multipart` responde 415.
- `draft` pode ser `{ "error": "theme_corrupted" }`: um rascunho ilegível não derruba o tema publicado.
- Desfoque: `assets/<sha256>.blur<n>.webp`, com `n` em 4, 8, 12, 16, 24, 32 ou 40. É gerado no primeiro pedido, guardado em `assets/derived/` e não entra na exportação.

### 12.3 Limites

| Item | Limite |
|---|---|
| Pacote compactado / extraído | 40 MB / 80 MB |
| Entradas no zip | 64 |
| Imagem | 10 MB, 4096px por lado |
| Fonte | 2 MB, até 4 por tema, só WOFF2 com assinatura válida |
| `theme.json` / `theme.css` | 256 KB / 128 KB |
| Temas por usuário | 100 |
| Assets por tema | 48 e 36 MB somados, para todo tema caber no pacote |
| Imagens a normalizar por importação | 200 megapixels |

O extrator é próprio. Antes de extrair, só aceita `theme.json`, `theme.css`, `assets/<sha256>.<ext>` e `LICENSES/<nome>.txt`. Recusa duplicatas sem diferenciar maiúsculas, links, `:` e nomes reservados do Windows, e conta bytes reais. O hash de cada asset é recalculado.

### 12.4 Tempo real

`GET /v1/events/global` ganha o evento `theme.changed`, com cursor em `user_theme_state.revision`. Outras janelas, inclusive a do Orin PC, recarregam o tema. Como o cliente pode perder eventos ao reconectar, ele também relê `/active` ao reconectar, ao ganhar foco e no polling. O único cliente de eventos globais hoje nasce no `OrinActivityCenter` (`:1116`), que não existe em `/orin-pc/screen` nem em Configurações; o `ThemeProvider` passa a assiná-lo, compartilhando a mesma conexão. **Ela só abre com a sessão confirmada** e é recriada na troca de usuário, porque o cliente cai para polling após 3 erros e não volta (`globalEventsClient.ts:85-110`).

## 13. Editor e galeria

- **Galeria** em Configurações > Geral > Aparência: embutidos, exemplos e meus temas, com aplicar, editar, duplicar, exportar, importar e excluir, além do tema por modo.
- **Editor** como painel acoplado ao app real, com abas Cores, Peças, Imagens, Fontes, Layout e CSS. Ele permanece aberto ao navegar.
- **Selecionar no app:** um modo de inspeção destaca a peça sob o cursor e abre os controles dela. Ele captura o clique, então nada é acionado por engano.
- **Rascunho:** as mudanças ficam em `draft/` no servidor e aparecem só na janela do editor até a pessoa salvar, que é publicar o rascunho. Há desfazer e refazer (50 passos), descartar e aviso ao sair com mudanças.
- **Prévia de estados:** amostra com botões, balões, código, erro, permissão e campo desabilitado.
- Todo o editor funciona por teclado e tem textos em todos os idiomas do app.

## 14. IA

- **Ferramentas:** `ListThemes`, `ReadTheme`, `CreateTheme` e `UpdateTheme`, nos modos Chat, Code e Pulse. Não existe ferramenta para aplicar, aprovar CSS ou excluir.
- `CreateTheme` aceita imagens do workspace: o servidor extrai a paleta com Pillow e as copia para o tema. Artes novas usam a `GenerateImage` existente.
- O resultado aparece num cartão `theme_proposal` com miniatura e os botões **Prévia**, **Aplicar** e **Editar**. A prévia é desfeita ao fechar.
- `CreateTheme` publica um tema novo, que não está em uso. **`UpdateTheme` sempre grava em `draft/`.** `ReadTheme` devolve o rascunho, a origem e o ETag dele. O agente pode atualizar o próprio rascunho se o ETag lido ainda valer. Quando a pessoa edita, a origem vira `user`, e a ferramenta passa a devolver conflito.
- **Aplicar** no cartão publica o rascunho, se houver, e então grava a escolha ativa. CSS pendente continua pendente e o cartão avisa isso.
- Um cartão antigo mostra "tema alterado depois" quando o ETag não é mais o mesmo.
- Pedidos de personagem ou obra protegida: a ferramenta orienta o modelo a criar arte original no estilo pedido. Imagens enviadas pela pessoa são de responsabilidade dela.

## 15. Desktop

- Novo IPC `desktop:set-window-theme`, aceito só da janela principal na origem do app, com cores hexadecimais validadas. Atualiza os símbolos da barra e o fundo da janela e grava a preferência para a próxima abertura.
- Isso também corrige os símbolos claros sobre o tema claro atual.

## 16. Critérios de aceite

1. Sem tema ativo, o estilo computado das telas principais é igual ao anterior nos 5 temas embutidos com os 6 acentos.
2. Criar um tema, aplicar, fechar e reabrir o app mantém o resultado, sem clarão do tema padrão.
3. Exportar e importar em outro perfil produz o mesmo visual.
4. Trocar entre conversas Chat, Code e Pulse aplica o tema certo sem mover sidebar nem cabeçalho.
5. Um pacote hostil não carrega nada externo, não alcança superfícies protegidas e não grava fora da pasta do tema.
6. O modo seguro funciona com qualquer tema, inclusive um que quebre o React.
7. Os 4 exemplos passam em contraste AA e axe nas telas principais, com arte original e fontes de licença livre incluída.
8. Trocar de tema leva menos de 100 ms. Na rolagem de uma conversa de 200 mensagens, o p95 do tempo de quadro com imagens fica no máximo 10% acima do tema padrão (mediana de 5 execuções na máquina de desenvolvimento).
9. Usuário B não lê, edita, exporta nem ativa temas do usuário A.
