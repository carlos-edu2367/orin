# Temas personalizados

Um tema muda cores, fontes, forma das peças, imagens e layout do Orin. Ele pode valer para o app inteiro ou só para Chat, Code ou Pulse. Sem tema ativo, o Orin fica como sempre foi.

## Usar

Abra **Configurações > Geral e Aparência > Temas**.

- **Aplicar** um exemplo ou um tema seu, ou escolher um tema para cada modo.
- **Criar novo** ou **Editar** abre o editor ao lado do app, com abas de cores, peças, imagens, fontes, layout e CSS. Editar um exemplo cria uma cópia.
- **Rascunho:** o que você muda aparece só naquela janela até **Salvar**.
- **Importar e exportar** usam arquivos `.orintheme`.
- **Usar o layout do tema** desligado mantém o seu layout e aplica só o visual.

Também dá para pedir no chat: "faz um tema com essa imagem". O Orin cria a proposta num cartão, e nada muda até você clicar em **Aplicar**.

### Se um tema atrapalhar

Aperte `Ctrl+Alt+Shift+0` ou abra o app com `?theme=safe`. O modo seguro desliga os temas na hora, e um aviso no app oferece reativar, editar o seu tema ou voltar ao visual padrão.

## O que um tema não pode mudar

- Pedidos de permissão, aprovações, perguntas do agente, segredos e login seguem as cores e os cantos do tema, sempre com contraste corrigido. Peças, imagens, CSS e fontes de um pacote não chegam a eles.
- Tamanho da fonte do chat, contraste das ferramentas e redução de movimento são escolhas da pessoa.
- Não há vídeo, som, SVG nem carga de arquivos externos.

### Imagens animadas

WebP e GIF animados tocam em fundos, figuras, adesivos e texturas. O GIF é convertido para WebP animado ao entrar no tema. O limite por animação é de 10 MB, 600 quadros e 300 megapixels somados entre os quadros.

A imagem fica parada no primeiro quadro quando a pessoa reduz o movimento (no Orin ou no sistema), quando a posição usa desfoque e quando é citada no `theme.css`.

## Formato do pacote

```text
meu-tema.orintheme          (zip)
  theme.json                obrigatório
  theme.css                 opcional
  assets/<sha256>.<ext>     png, webp, jpg ou woff2
  LICENSES/<nome>.txt       opcional
```

| Item | Limite |
|---|---|
| Pacote compactado / extraído | 40 MB / 80 MB |
| Arquivos no pacote | 64 |
| Imagem | 10 MB e 4096px por lado |
| Fonte | 2 MB, até 4 por tema, só WOFF2 |
| `theme.json` / `theme.css` | 256 KB / 128 KB |
| Imagens e fontes por tema | 48 arquivos e 36 MB somados |
| Soma das imagens | 200 megapixels |
| Licenças | 8 arquivos de até 256 KB |
| Temas por usuário | 100 |

As imagens são reencodadas e perdem os metadados. Um pacote com qualquer outro arquivo é recusado.

## `theme.json`

Campos desconhecidos são recusados. O menor tema válido:

```json
{
  "schemaVersion": 1,
  "name": "Meu tema",
  "variants": {
    "dark": {
      "palette": { "background": "#12131a", "surface": "#1b1d27", "text": "#f2f2f5", "accent": "#7aa2f7" }
    }
  }
}
```

Os demais tons saem dessas quatro cores. Com as variantes `dark` e `light`, vale a preferência da pessoa; com uma só, ela vale sempre.

| Campo | Conteúdo |
|---|---|
| `variants.<v>.tokens` | Ajuste fino de qualquer cor derivada, por nome (`--orin-accent-hover`) |
| `typography.ui`, `typography.code` | `stack` (`orin`, `system`, `rounded`, `serif`, `mono`, `pixel`, `handwritten`) e `faces` com fontes do pacote |
| `shape` | `radius` (0 a 2), `borderWidth` (0 a 4), `glass` (0 a 2) e `bubble` |
| `shape.bubble` | `shape` (`rounded`, `square`, `cut`, `manga`, `pixel`) e `tail` |
| `parts` | Ajustes por peça |
| `images` | Imagem por posição |
| `layout` | Sidebar, cabeçalho, densidade, composer e painel do Code |
| `terminal` | Fundo, texto, cursor e 16 cores ANSI |

Uma cor é `#rgb`, `#rrggbb`, `#rrggbbaa` ou `token:--orin-accent`. Uma imagem ou fonte é `asset:<sha256>`.

### Peças

`app`, `sidebar`, `header`, `composer`, `button`, `button-primary`, `icon-button`, `tab`, `chip`, `badge`, `card`, `field`, `modal`, `popover`, `bubble-user`, `bubble-assistant`, `code-block` e `tool-card`.

Conforme a peça, dá para mudar `background` (cor, gradiente ou textura), `color`, `radius`, `border`, `shadow` (até 3), `frame` (moldura por imagem) e `states`. Os estados variam:

| Peça | Estados |
|---|---|
| `button`, `button-primary`, `icon-button` | `hover`, `active`, `disabled` |
| `tab`, `chip`, `card`, `bubble-user`, `bubble-assistant`, `tool-card` | `hover` |
| `field` | `hover`, `focus`, `disabled` |

As demais peças não têm estados.

```json
"parts": {
  "button": {
    "radius": 4,
    "border": { "color": "token:--orin-accent", "width": 2 },
    "states": { "hover": { "background": "token:--orin-accent-soft" } }
  }
}
```

### Imagens

`app-background`, `chat-background`, `sidebar-background`, `home-hero`, `mascot`, `assistant-avatar`, `sticker-top-right`, `sticker-bottom-right` e `empty-state`.

Os fundos aceitam encaixe, posição, repetição, opacidade, desfoque e véu. O véu é a camada de cor que mantém o texto legível sobre a imagem.

Os adesivos (`sticker-top-right` e `sticker-bottom-right`) podem se mover sem parar com `motion`: um movimento pronto (`float`, `sway`, `bounce`, `spin`, `pulse` ou `wiggle`, com `intensity`) ou os seus quadros-chave:

```json
"sticker-top-right": {
  "image": "asset:<sha256>",
  "motion": {
    "duration": 5,
    "origin": { "x": 50, "y": 100 },
    "steps": [
      { "at": 0, "rotate": -4 },
      { "at": 50, "y": -8, "rotate": 5, "scaleY": 1.04 },
      { "at": 100, "rotate": -4 }
    ]
  }
}
```

Cada quadro aceita `x`, `y` (% do tamanho), `rotate` (graus), `scale`, `scaleX`, `scaleY`, `opacity` e `easing`. São de 2 a 24 quadros, em ordem; o que faltar fica em repouso. Com movimento reduzido, o adesivo para.

A lista completa, com todas as faixas, está em [`theme.schema.json`](../src/agentos/themes/contract/theme.schema.json).

## CSS livre

Os seletores usam os nomes públicos das peças, com o prefixo `orin-`:

```css
orin-button:hover {
  border-radius: 4px;
  background-image: linear-gradient(#202433, #2a3047);
}
```

- **Seletores:** peças, descendência entre peças, `:hover`, `:active`, `:focus-visible`, `:disabled`, `::before` e `::after`.
- **Propriedades:** cor, fundo, borda, sombra, `padding`, estilo do texto, `transition` e `animation`, todas com limites.
- **Fora da lista:** tudo que possa esconder, mover ou cobrir algo, como `position`, `display`, `opacity`, `transform` e dimensões, além de `!important`, variáveis e endereços externos.

O Orin nunca usa o texto original. Ele gera um CSS novo só com o que é permitido e mostra o que foi removido. O CSS de um pacote ou do agente fica **pendente** até você aprovar, e qualquer mudança nele pede nova aprovação.

## Direitos sobre imagens e fontes

Use arte sua ou com licença que permita o uso, e inclua a licença das fontes em `LICENSES/`. Os exemplos do Orin trazem arte original, criada com geração de imagem (fontes em `scripts/theme_art/`, montadas por `scripts/build_theme_presets.py`).
