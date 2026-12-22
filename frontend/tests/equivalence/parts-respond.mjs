/* global document, getComputedStyle */
/**
 * Confere no Chromium se cada seletor de `parts.json` responde às variáveis da própria peça.
 *
 * Os testes de CSS por leitura só sabem que a variável é lida em algum lugar. Aqui a pergunta é se ela VENCE a
 * cascata: `border: ...` zera `border-image`, por exemplo, e uma leitura correta em regra fraca não faz nada.
 *
 * Os casos vêm de dois lugares:
 * - o JSX: cada elemento com a classe, com a tag, as classes e os ancestrais reais do arquivo;
 * - o CSS: os ancestrais citados nas regras que têm a classe como alvo, porque o ancestral pode estar em outro arquivo.
 *
 * Onde o contrato manda preservar a aparência (modo shell, `/btw`), a prova é a inversa: a peça não pode aparecer.
 *
 * Uso (cwd = frontend): node tests/equivalence/parts-respond.mjs [--json saida.json]
 * Sai com 1 se houver falha. Cada estado recebe um valor diferente do da base, porque ler a base no lugar do estado é
 * justamente o erro que se procura.
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright'
import postcss from 'postcss'
import selectorParser from 'postcss-selector-parser'
import tailwindcss from 'tailwindcss'
import ts from 'typescript'
import { FOCUS_SUFFIXES, INNER_SELECTORS, PART_STATES } from '../../scripts/theme-parts-css.mjs'

const CONTRACT = 'src/features/themes/contract/parts.json'
/** Combinações que não são a peça: outra classe do elemento, ou o ancestral, manda na aparência. */
const SKIP = [
  { classes: 'visually-hidden', reason: 'elemento escondido, só para leitor de tela' },
  { classes: 'approval-card__folder-btn', reason: 'dentro de superfície protegida' },
  { classes: 'settings-drawer', context: 'slide-over-drawer', reason: 'a gaveta de fora já é a peça; a de dentro é transparente' },
  { classes: 'agents-studio__icon-button', hover: true, reason: 'botão de excluir: o hover fica vermelho de propósito' },
]
/** Contextos com significado próprio: o contrato manda manter a aparência original. */
const PRESERVED_CONTEXT = /composer--(btw|shell)/
const STATE_CLASS = /^(is-|has-)|--(danger|danger-ghost|shell|btw|error|warning|warn|success|pass|fail|running|failed|active|selected|open|empty)$/
const TAG_BY_PART = {
  button: 'button', 'button-primary': 'button', 'icon-button': 'button', tab: 'button', chip: 'button', field: 'input',
}
const VOID_TAGS = new Set(['input', 'img', 'br', 'hr'])

function walk(dir, extension) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.posix.join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === '__tests__' ? [] : walk(full, extension)
    return entry.name.endsWith(extension) && !/\.test\.tsx?$/.test(entry.name) ? [full] : []
  })
}

/** Marca, ao lado de cada declaração, de onde ela veio: a cascata resolve sozinha qual venceu. */
const TRACKED = [
  ['bg', /^background(-color|-image)?$/],
  ['color', /^color$/],
  ['radius', /^border-radius$/],
  ['shadow', /^box-shadow$/],
  ['border-color', /^border(-(top|right|bottom|left|block|inline))?(-color)?$/],
  ['border-width', /^border(-(top|right|bottom|left|block|inline))?(-width)?$/],
  ['border-style', /^border(-(top|right|bottom|left|block|inline))?(-style)?$/],
  ['frame', /^border(-image)?$/],
]
const oneLine = (text, max) => text.replace(/\s+/g, ' ').slice(0, max)
async function annotated(file) {
  const source = fs.readFileSync(file, 'utf8')
  // index.css traz o preflight e os utilitários: gerados pelo Tailwind de verdade, como no app
  const { root } = source.includes('@tailwind')
    ? await postcss([tailwindcss({ config: './tailwind.config.ts' })]).process(source, { from: file })
    : { root: postcss.parse(source, { from: file }) }
  root.walkDecls((decl) => {
    if (decl.prop.startsWith('--') || decl.parent?.type !== 'rule' || decl.parent.parent?.name?.endsWith('keyframes')) return
    for (const [suffix, re] of TRACKED) {
      if (!re.test(decl.prop)) continue
      const text = `${file.replace('src/', '')}:${decl.source?.start?.line} ${oneLine(decl.parent.selector, 90)} { ${decl.prop}: ${oneLine(decl.value, 110)} }`
      decl.after({ prop: `--src-${suffix}`, value: `'${text.replace(/['\\]/g, '"')}'`, important: decl.important })
    }
  })
  return root.toString()
}

const globalFiles = [...fs.readFileSync('src/main.tsx', 'utf8').matchAll(/import '\.\/(styles\/[^']+\.css)'/g)].map((m) => `src/${m[1]}`)
const featureFiles = walk('src', '.css').filter((f) => !globalFiles.includes(f)).sort()
const sheets = new Map()
for (const file of [...globalFiles, ...featureFiles]) sheets.set(file, await annotated(file))
const join = (list) => [`*{${TRACKED.map(([s]) => `--src-${s}:none`).join(';')}}`, ...list.map((f) => sheets.get(f))].join('\n')
/** O CSS de um componente entra antes dos globais quando o App o importa direto, e depois quando a tela é carregada sob demanda. */
const orders = { eager: join([...featureFiles, ...globalFiles]), lazy: join([...globalFiles, ...featureFiles]) }

const { parts } = JSON.parse(fs.readFileSync(CONTRACT, 'utf8'))
const names = Object.keys(parts)
/** @type {Map<string, string[]>} */
const partsByClass = new Map()
const preservedClasses = new Set()
for (const [part, def] of Object.entries(parts)) {
  for (const sel of [...def.selectors, ...Object.values(def.variants).flatMap((v) => v.selectors)]) {
    if (!/^\.[\w-]+$/.test(sel)) throw new Error(`Seletor composto no contrato: ${sel}`)
    partsByClass.set(sel.slice(1), [...(partsByClass.get(sel.slice(1)) ?? []), part])
  }
  for (const sel of def.preserved) if (/^\.[\w-]+$/.test(sel)) preservedClasses.add(sel.slice(1))
}

/** Opções de classe de um atributo: literal, cada lado de um ternário, ou a parte fixa de um template. */
function classOptions(node) {
  if (!node) return []
  if (ts.isJsxExpression(node)) return classOptions(node.expression)
  if (ts.isStringLiteralLike(node)) return [node.text]
  if (ts.isParenthesizedExpression(node)) return classOptions(node.expression)
  if (ts.isConditionalExpression(node)) return [...classOptions(node.whenTrue), ...classOptions(node.whenFalse)]
  if (ts.isTemplateExpression(node)) {
    let text = node.head.text
    const extras = []
    for (const span of node.templateSpans) {
      // `x${aberto ? ' is-open' : ''}` é a classe x inteira; em `x--${tipo}`, x-- é só o começo de um nome dinâmico
      const literals = classOptions(span.expression)
      const separate = literals.length > 0 && literals.every((t) => t === '' || /^\s/.test(t))
      if (separate) extras.push(...literals.filter((t) => t.trim()))
      else text = text.replace(/\S+$/, '')
      text += ` ${span.literal.text.replace(separate ? /^$/ : /^\S+/, '')}`
    }
    return [text, ...extras.map((t) => text + t)]
  }
  const literals = []
  const visit = (n) => (ts.isStringLiteralLike(n) ? literals.push(n.text) : ts.forEachChild(n, visit))
  ts.forEachChild(node, visit)
  return literals.length ? [literals.join(' ')] : []
}
const clean = (text) => text.split(/\s+/).filter((t) => /^[a-z][\w-]*$/.test(t) && !STATE_CLASS.test(t)).join(' ')

/** Elementos do JSX com alguma classe do contrato, com a cadeia de ancestrais do mesmo arquivo. */
function collectFromJsx() {
  const found = []
  for (const file of walk('src', '.tsx')) {
    const sf = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
    const visit = (node, chain) => {
      if (ts.isFunctionLike(node) && node.parent && !ts.isJsxExpression(node.parent) && !ts.isCallExpression(node.parent)) chain = []
      const opening = ts.isJsxElement(node) ? node.openingElement : ts.isJsxSelfClosingElement(node) ? node : null
      if (opening) {
        const attrs = opening.attributes.properties.filter(ts.isJsxAttribute)
        const rawTag = opening.tagName.getText(sf).replace(/^motion\./, '')
        const tag = /^[a-z][a-z0-9]*$/.test(rawTag) ? rawTag : 'div'
        const options = classOptions(attrs.find((a) => a.name.getText(sf) === 'className')?.initializer).map(clean)
        // Superfície protegida não segue o tema, nem o que está dentro dela
        const isProtected = rawTag === 'ProtectedSurface'
        for (const classes of new Set(options)) {
          for (const name of classes.split(' ')) {
            if (partsByClass.has(name)) found.push({ name, tag, classes, chain, file })
          }
        }
        if (isProtected) return
        if (options.length || tag !== 'div') chain = [...chain, { tag, classes: options[0] ?? '' }]
      }
      ts.forEachChild(node, (child) => visit(child, chain))
    }
    visit(sf, [])
  }
  return found
}

/** Ancestrais citados nas regras em que a classe é o alvo, sem estados. */
function collectFromCss() {
  const contexts = new Map([...partsByClass.keys()].map((name) => [name, new Set([''])]))
  postcss.parse(orders.lazy).walkRules((rule) => {
    if (rule.parent?.type === 'atrule' && /keyframes$/.test(rule.parent.name)) return
    selectorParser((list) => {
      list.each((sel) => {
        const compounds = [[]]
        sel.each((node) => (node.type === 'combinator' ? compounds.push([]) : compounds.at(-1).push(node)))
        const targets = compounds.at(-1).filter((n) => n.type === 'class' && contexts.has(n.value))
        if (targets.length === 0 || compounds.length < 2) return
        const key = compounds
          .slice(0, -1)
          .map((nodes) => nodes.filter((n) => n.type === 'class' && !n.value.startsWith('is-')).map((n) => n.value).join('.'))
          .filter(Boolean)
          .join(' ')
        for (const target of targets) contexts.get(target.value).add(key)
      })
    }).processSync(rule.selector)
  })
  return contexts
}

const STATES = ['', 'hover', 'active', 'focus', 'disabled']
const STATE_PROPS = ['bg', 'color', 'border-color', 'shadow']
/** O azul diz de qual estado veio a cor; peça sem aquele estado usa o valor da base, como o compilador faz. */
const probe = (part, state = '') => {
  const i = names.indexOf(part) + 1
  const blue = 7 + 10 * (PART_STATES[part]?.includes(state) ? STATES.indexOf(state) : 0)
  return {
    bg: `rgb(${i}, 201, ${blue})`,
    color: `rgb(${i}, 202, ${blue})`,
    'border-color': `rgb(${i}, 203, ${blue})`,
    'border-width': `${i + 3}px`,
    'border-style': 'dashed',
    radius: `${i + 30}px`,
    shadow: `rgb(${i}, 204, ${blue}) 0px 0px 5px 0px`,
    frame: `linear-gradient(rgb(${i}, 205, 7), rgb(0, 0, 0)) 1`,
  }
}
const vars = names
  .flatMap((part) =>
    STATES.flatMap((state) =>
      Object.entries(probe(part, state)).map(([k, v]) => `--orin-part-${part}-${k}${state && `-${state}`}: ${v};`),
    ),
  )
  .join('')

const cases = new Map()
function addCase(name, tag, classes, chain) {
  const own = classes.split(' ')
  const around = chain.flatMap((c) => c.classes.split(' '))
  if (own.some((c) => preservedClasses.has(c))) return
  if (SKIP.some((s) => own.includes(s.classes) && !s.hover && (!s.context || around.includes(s.context)))) return
  for (const part of partsByClass.get(name)) {
    if (part === 'app') continue
    const key = [part, tag, classes, ...chain.map((c) => `${c.tag}.${c.classes}`)].join('|')
    if (!cases.has(key)) cases.set(key, { part, name, tag, classes, chain, preserved: around.some((c) => PRESERVED_CONTEXT.test(c)) })
  }
}
const fromJsx = collectFromJsx()
const shapes = new Map()
for (const { name, tag, classes, chain } of fromJsx) {
  addCase(name, tag, classes, chain)
  shapes.set(name, [...(shapes.get(name) ?? []), { tag, classes }])
}
for (const [name, contexts] of collectFromCss()) {
  const bemBase = name.match(/^([a-z][\w-]*)--[\w-]+$/)?.[1]
  const fallbackClasses = bemBase ? `${bemBase} ${name}` : name
  const forms = shapes.get(name) ?? [{ tag: TAG_BY_PART[partsByClass.get(name)[0]] ?? 'div', classes: fallbackClasses }]
  for (const context of contexts) {
    const chain = context.split(' ').filter(Boolean).map((c) => ({ tag: 'div', classes: c.split('.').join(' ') }))
    for (const { tag, classes } of forms) addCase(name, tag, classes, chain)
  }
}
const list = [...cases.values()]

const html = list
  .map(({ tag, classes, chain }, i) => {
    // `button` não aceita outro `button` dentro, e o analisador de HTML desmontaria a cadeia
    const wrap = chain.map((c) => ({ ...c, tag: /^(button|a|p|select|table|t[a-z]+)$/.test(c.tag) ? 'div' : c.tag }))
    const open = wrap.map((c) => `<${c.tag} class="${c.classes}">`).join('')
    const close = wrap.map((c) => `</${c.tag}>`).reverse().join('')
    const safe = /^(t[a-z]+|option)$/.test(tag) ? 'div' : tag
    return `${open}<${safe} id="c${i}" class="${classes}">${VOID_TAGS.has(safe) ? '' : `x</${safe}>`}${close}`
  })
  .join('\n')

const SUFFIXES = {
  background: ['bg'], color: ['color'], radius: ['radius'], border: ['border-color', 'border-width', 'border-style'], shadow: ['shadow'], frame: ['frame'],
}
/** O estado vira classe para existir na página inteira de uma vez, com a mesma especificidade. */
const asStateClass = (text) =>
  text
    .replace(/:hover\b/g, '.t-hover')
    .replace(/:active\b/g, '.t-active')
    .replace(/:focus(-within|-visible)?\b/g, '.t-focus')
    .replace(/:disabled\b/g, '.t-disabled')
/** Só se pressiona o que está sob o cursor. */
const CLASSES_BY_STATE = { hover: 't-hover', active: 't-hover t-active', focus: 't-focus', disabled: 't-disabled' }
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []
try {
  for (const [order, css] of Object.entries(orders)) {
    for (const [variant, state] of STATES.flatMap((s) => [['dark', s], ['light', s]])) {
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
      await page.setContent(`<!doctype html><html data-custom-theme="x" data-theme="${variant}" data-accent="violet" data-glass="standard"><head><style>${state ? asStateClass(css) : css}
html[data-custom-theme]{${vars}} *,*::before,*::after{transition:none!important;animation:none!important}</style></head><body>${state ? html.replace(/(<\w+ id="c\d+" class=")/g, `$1${CLASSES_BY_STATE[state]} `) : html}</body></html>`)
      const read = await page.evaluate(
        (count) =>
          Array.from({ length: count }, (_, i) => {
            const s = getComputedStyle(document.getElementById(`c${i}`))
            const sides = ['top', 'right', 'bottom', 'left']
            const side = (what) => sides.map((x) => s.getPropertyValue(`border-${x}-${what}`)).join(' ')
            return {
              bg: `${s.backgroundColor} ${s.backgroundImage}`,
              color: s.color,
              radius: ` ${s.borderTopLeftRadius} ${s.borderBottomRightRadius}`,
              'border-color': side('color'),
              'border-width': ` ${side('width')}`,
              'border-style': side('style'),
              shadow: s.boxShadow,
              frame: s.borderImageSource,
              src: Object.fromEntries(['bg', 'color', 'radius', 'shadow', 'border-color', 'border-width', 'border-style', 'frame'].map((k) => [k, s.getPropertyValue(`--src-${k}`)])),
            }
          }),
        list.length,
      )
      await page.close()
      list.forEach(({ part, name, tag, classes, chain, preserved }, i) => {
        if (state && !PART_STATES[part]?.includes(state)) return
        const own = classes.split(' ')
        const all = [...new Set([part, ...own.flatMap((c) => partsByClass.get(c) ?? [])])]
        // Um primário também tem a classe do botão comum, mas precisa obedecer à própria peça
        const accepted = all.includes('button-primary') ? ['button-primary'] : all
        const matches = (suffix, candidates) =>
          candidates.map((c) => probe(c, state)).some((p) => {
            const want = suffix === 'frame' ? p.frame.replace(/ 1$/, '') : /width|radius/.test(suffix) ? ` ${p[suffix]}` : p[suffix]
            // Uma imagem literal por cima da cor do tema esconderia o fundo; a seta de um select é a exceção
            if (suffix === 'bg' && !/ (none|url\("data:image\/svg)/.test(read[i].bg)) return false
            return read[i][suffix].includes(want)
          })
        const report = (suffix, why) =>
          failures.push({
            variant: `${variant}${state && `:${state}`}`, order, part, sel: `.${name}`, tag, classes,
            context: chain.map((c) => `${c.tag}.${c.classes.split(' ').join('.')}`).join(' > '),
            suffix, why, got: read[i][suffix].slice(0, 90), winner: read[i].src[suffix],
          })
        if (preserved) {
          for (const suffix of ['border-color', 'frame', 'shadow']) {
            if (parts[part].properties.includes(suffix.split('-')[0]) && matches(suffix, all)) report(suffix, 'deveria manter a aparência original')
          }
          return
        }
        for (const suffix of parts[part].properties.flatMap((p) => SUFFIXES[p] ?? [])) {
          if (INNER_SELECTORS.includes(`.${name}`) && !['bg', 'color'].includes(suffix)) continue
          if (state && !(state === 'focus' ? FOCUS_SUFFIXES : STATE_PROPS).includes(suffix)) continue
          if (matches(suffix, accepted)) continue
          if (/hover|active/.test(state) && SKIP.some((s) => s.hover && own.includes(s.classes))) continue
          report(suffix, 'não respondeu')
        }
      })
    }
  }
} finally {
  await browser.close()
}

const out = process.argv.indexOf('--json')
if (out > 0) fs.writeFileSync(process.argv[out + 1], JSON.stringify(failures, null, 1))
const byRule = new Map()
for (const f of failures) {
  const key = `${f.variant.split(':')[1] ?? 'base'} | ${f.suffix} | ${f.sel} | ${f.why} | ${f.winner}`
  byRule.set(key, (byRule.get(key) ?? 0) + 1)
}
for (const [key, count] of byRule) console.log(`${count}x ${key}`)
console.log(`casos=${list.length} (${fromJsx.length} elementos no JSX) x20 (claro/escuro, 5 estados, ordem do CSS); falhas=${failures.length}`)
process.exitCode = failures.length ? 1 : 0
