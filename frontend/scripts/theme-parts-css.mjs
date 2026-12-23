/**
 * Gera `src/styles/themeParts.css` a partir de `parts.json`: a leitura de reserva de cada peça.
 *
 * A maioria dos componentes lê `--orin-part-<peça>-<ajuste>` na própria regra. Quando o componente não declara a
 * propriedade (um botão sem sombra, um cartão que herda a cor), ninguém a leria e o tema não faria nada. Este arquivo
 * cobre esses casos com especificidade mínima e o valor inicial como reserva: qualquer regra do componente vence, e sem
 * tema o resultado é o mesmo de antes.
 *
 * A moldura é diferente: `border: ...` zera `border-image`, então a regra dela precisa vencer o componente. Por isso só
 * existe com um tema ativo (`html[data-custom-theme]`).
 *
 * Nos estados (hover, pressionado, foco, desabilitado), poucos componentes leem a variável própria. Com tema ativo, a
 * regra troca no elemento o valor da variável que o componente já lê. Como tem especificidade zero, perde para quem
 * zera a variável (perigo, selecionado), e onde ela não existe vale o original.
 *
 * Uso (cwd = frontend): node scripts/theme-parts-css.mjs [--check]
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const CONTRACT_PATH = path.join(ROOT, 'src/features/themes/contract/parts.json')
export const OUTPUT_PATH = path.join(ROOT, 'src/styles/themeParts.css')

/**
 * Peças sem nenhuma borda no componente. Não vale para todas: num cabeçalho que só tem `border-bottom`, a reserva
 * desenharia os outros três lados quando o tema definisse a borda.
 */
export const BORDERLESS_SELECTORS = [
  '.activity-card',
  '.activity-card--tool',
  '.agent-exchange',
  '.btw-card--expanded',
  '.chat-header-workbench-btn__badge',
  '.chat__workspace-drawer',
  '.hub-page__tab-badge',
  '.memory-learned',
  '.memory-review__badge',
  '.orin-pc-context-toggle',
  '.primary-button',
  '.workspace-file-preview__close',
  '.workspace-navigation__mobile-trigger',
]

/** Parte de dentro de uma peça: recebe fundo e cor, mas raio, sombra e moldura já são do bloco que a contém. */
export const INNER_SELECTORS = ['.markdown-code-block__header']

/** Cor de borda que o preflight do Tailwind dá a todo elemento; mantê-la preserva o valor computado sem tema. */
const PREFLIGHT_BORDER_COLOR = '#e5e7eb'
/** O preflight declara a cor destes elementos com especificidade 0,0,1; a reserva precisa empatar para valer. */
const CONTROLS = ':is(button, a, input, select, textarea)'
/** Campos têm fundo próprio do navegador, que uma regra de autor apagaria. */
const NOT_FIELD = ':not(input, select, textarea)'
/** Quatro repetições: vence toda regra de componente e fica abaixo do CSS livre do tema. */
const THEMED = 'html[data-custom-theme][data-custom-theme][data-custom-theme][data-custom-theme]'

/**
 * Estados de cada peça, iguais aos de `theme.schema.json`. A ordem importa: o último que casar vence.
 * `sets` são as variáveis que o componente pode estar lendo naquele momento; nunca a do próprio estado, que é a origem.
 */
export const PART_STATES = {
  button: ['hover', 'active', 'disabled'],
  'button-primary': ['hover', 'active', 'disabled'],
  'icon-button': ['hover', 'active', 'disabled'],
  tab: ['hover'],
  chip: ['hover'],
  card: ['hover'],
  'tool-card': ['hover'],
  'bubble-user': ['hover'],
  'bubble-assistant': ['hover'],
  field: ['hover', 'focus', 'disabled'],
}
const STATE_RULES = {
  hover: { selector: ':hover:not(:disabled)', sets: [''] },
  focus: { selector: ':focus-within:not(:disabled)', sets: ['', '-hover'] },
  active: { selector: ':active:not(:disabled)', sets: ['', '-hover', '-focus'] },
  disabled: { selector: ':is(:disabled, [aria-disabled="true"])', sets: ['', '-hover', '-focus', '-active'] },
}
const STATE_SUFFIXES = { background: 'bg', color: 'color', border: 'border-color', shadow: 'shadow' }
/** Borda e sombra são o anel de foco do campo: seguem os tokens `--orin-border-focus` e `--orin-accent`, nunca a peça. */
export const FOCUS_SUFFIXES = ['bg', 'color']
/** Peças que podem conter outra igual: a de dentro herdaria o hover da de fora sem estar sob o cursor. */
const NESTABLE = ['card', 'tool-card']

const list = (selectors) => selectors.join(',\n  ')
const mapList = (selectors, wrap) => selectors.map(wrap).join(',\n')
const rule = (selector, declarations) => `${selector} {\n${declarations.map((d) => `  ${d};`).join('\n')}\n}\n`

export function buildThemePartsCss(contract) {
  const blocks = [
    '/* Gerado por scripts/theme-parts-css.mjs a partir de parts.json. Não edite à mão. */\n',
  ]
  const known = new Set()
  for (const [name, part] of Object.entries(contract.parts)) {
    if (name === 'app') continue
    const selectors = [...new Set([...part.selectors, ...Object.values(part.variants).flatMap((variant) => variant.selectors)])]
    selectors.forEach((sel) => known.add(sel))
    // Emite cada seletor individualmente para que o motor de estilo indexe por classe
    // (evitando que `:where(a, b, ...)` ou `:is(a, b, ...)` caia no bucket universal).
    const all = mapList(selectors, (sel) => `:where(${sel})`)
    const read = (suffix, fallback) => `var(--orin-part-${name}-${suffix}, ${fallback})`
    const has = (property) => part.properties.includes(property)

    const outer = selectors.filter((sel) => !INNER_SELECTORS.includes(sel))
    const base = []
    if (has('color')) base.push(`color: ${read('color', 'inherit')}`)
    blocks.push(`/* ${name} */\n${base.length > 0 ? rule(all, base) : ''}`)
    const shape = []
    if (has('radius')) shape.push(`border-radius: ${read('radius', '0px')}`)
    if (has('shadow')) shape.push(`box-shadow: ${read('shadow', 'none')}`)
    if (shape.length > 0) blocks.push(rule(mapList(outer, (sel) => `:where(${sel})`), shape))

    if (has('background')) blocks.push(rule(mapList(selectors, (sel) => `:where(${sel}${NOT_FIELD})`), [`background: ${read('bg', 'transparent')}`]))
    if (has('background')) blocks.push(rule(mapList(selectors, (sel) => `:is(button, a):where(${sel})`), [`background: ${read('bg', 'transparent')}`]))
    if (has('color')) blocks.push(rule(mapList(selectors, (sel) => `${CONTROLS}:where(${sel})`), [`color: ${read('color', 'inherit')}`]))

    const borderless = selectors.filter((sel) => BORDERLESS_SELECTORS.includes(sel))
    if (has('border') && borderless.length > 0) {
      blocks.push(
        rule(mapList(borderless, (sel) => `:where(${sel})`), [
          `border: ${read('border-width', '0px')} ${read('border-style', 'solid')} ${read('border-color', PREFLIGHT_BORDER_COLOR)}`,
        ]),
      )
    }
    if (has('frame')) {
      const original = part.preserved.filter((sel) => sel !== ':disabled')
      const preserved = original.length > 0 ? `:not(:where(${original.join(', ')}))` : ''
      blocks.push(rule(mapList(outer, (sel) => `${THEMED} ${sel}${preserved}`), [`border-image: ${read('frame', 'none')}`]))
    }

    const suffixes = part.properties.flatMap((property) => STATE_SUFFIXES[property] ?? [])
    const assign = (target, source) => (source === '-focus' ? suffixes.filter((s) => FOCUS_SUFFIXES.includes(s)) : suffixes).map((s) => `--orin-part-${name}-${s}${target}: var(--orin-part-${name}-${s}${source})`)
    const group = `:is(\n  ${list(selectors)}\n)`
    for (const state of PART_STATES[name] ?? []) {
      const { selector, sets } = STATE_RULES[state]
      blocks.push(
        rule(
          mapList(selectors, (sel) => `:where(html[data-custom-theme] ${sel}${selector})`),
          sets.flatMap((target) => assign(target, `-${state}`)),
        ),
      )
    }
    if (NESTABLE.includes(name)) {
      blocks.push(
        rule(
          mapList(selectors, (sel) => `:where(html[data-custom-theme] ${group}:hover ${sel}:not(:hover))`),
          assign('', '-rest'),
        ),
      )
    }
  }
  const unknown = BORDERLESS_SELECTORS.filter((sel) => !known.has(sel))
  if (unknown.length > 0) throw new Error(`Seletores sem borda fora do contrato: ${unknown.join(', ')}`)
  return blocks.join('\n')
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const css = buildThemePartsCss(JSON.parse(fs.readFileSync(CONTRACT_PATH, 'utf8')))
  const current = fs.existsSync(OUTPUT_PATH) ? fs.readFileSync(OUTPUT_PATH, 'utf8').replaceAll('\r\n', '\n') : ''
  if (process.argv.includes('--check')) {
    if (current !== css) {
      console.error('themeParts.css está desatualizado: rode node scripts/theme-parts-css.mjs')
      process.exitCode = 1
    }
  } else if (current !== css) {
    fs.writeFileSync(OUTPUT_PATH, css)
    console.log(`Gravado ${path.relative(ROOT, OUTPUT_PATH)}`)
  }
}
