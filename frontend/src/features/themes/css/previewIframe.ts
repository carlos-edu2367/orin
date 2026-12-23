/**
 * Static empty HTML shell for the CSS preview iframe.
 * Never interpolate untrusted CSS or strings into HTML; all content and filtered CSS
 * are populated exclusively through DOM APIs (`createElement`, `textContent`).
 */
export const PREVIEW_EMPTY_SRCDOC =
  '<!DOCTYPE html><html data-custom-theme="true" data-theme="dark"><head><meta charset="utf-8"><title>Orin CSS Preview</title></head><body></body></html>'

export type PreviewSampleLabels = {
  readonly buttonNormal: string
  readonly buttonPrimary: string
  readonly buttonDanger: string
  readonly buttonDisabled: string
  readonly cardTitle: string
  readonly cardBody: string
  readonly bubbleUser: string
  readonly bubbleAssistant: string
  readonly composerPlaceholder: string
  readonly toolCardTitle: string
  readonly chipLabel: string
  readonly protectedTitle: string
  readonly protectedBody: string
}

export type PopulatePreviewOptions = {
  readonly filteredCss: string
  readonly variant: 'dark' | 'light'
  readonly accent: string
  readonly labels: PreviewSampleLabels
  readonly parentDocument?: Document | null
}

const COPIED_ORIN_TOKENS = [
  '--orin-bg-primary',
  '--orin-bg-secondary',
  '--orin-surface-1',
  '--orin-surface-2',
  '--orin-surface-hover',
  '--orin-text-primary',
  '--orin-text-secondary',
  '--orin-text-muted',
  '--orin-accent',
  '--orin-accent-ink',
  '--orin-accent-bg',
  '--orin-accent-border',
  '--orin-border-subtle',
  '--orin-border-strong',
  '--orin-danger',
  '--orin-danger-bg',
  '--orin-danger-border',
  '--orin-font-sans',
  '--orin-font-mono',
  '--orin-r-6',
  '--orin-r-8',
  '--orin-r-10',
  '--orin-r-12',
  '--orin-r-pill',
] as const

const BASE_PREVIEW_CSS = `
*, *::before, *::after { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--orin-bg-primary, Canvas);
  color: var(--orin-text-primary, CanvasText);
  font-family: var(--orin-font-sans, system-ui, sans-serif);
  font-size: 13px;
  line-height: 1.4;
}
.preview-stage {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
}
.preview-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.button {
  appearance: none;
  border: 1px solid var(--orin-border-subtle, currentColor);
  background: var(--orin-surface-2, ButtonFace);
  color: var(--orin-text-primary, ButtonText);
  border-radius: var(--orin-r-8, 8px);
  padding: 5px 10px;
  font: inherit;
  cursor: pointer;
}
.button--primary {
  background: var(--orin-accent, Highlight);
  color: var(--orin-accent-ink, HighlightText);
  border-color: var(--orin-accent-border, var(--orin-accent, Highlight));
}
.button--danger {
  background: var(--orin-danger-bg, ButtonFace);
  color: var(--orin-danger, CanvasText);
  border-color: var(--orin-danger-border, currentColor);
}
.button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.unified-hub__card, .tool-card {
  border: 1px solid var(--orin-border-subtle, currentColor);
  background: var(--orin-surface-1, Canvas);
  border-radius: var(--orin-r-10, 10px);
  padding: 10px 12px;
}
.unified-hub__card p, .tool-card p {
  margin: 4px 0 0;
  color: var(--orin-text-secondary, CanvasText);
}
.bubble {
  border: 1px solid var(--orin-border-subtle, currentColor);
  border-radius: var(--orin-r-12, 12px);
  padding: 7px 10px;
  max-width: 85%;
}
.bubble--user {
  align-self: flex-end;
  background: var(--orin-accent-bg, ButtonFace);
}
.bubble--assistant {
  align-self: flex-start;
  background: var(--orin-surface-2, Canvas);
}
.chat-input-box {
  border: 1px solid var(--orin-border-subtle, currentColor);
  background: var(--orin-surface-2, Field);
  color: var(--orin-text-secondary, FieldText);
  border-radius: var(--orin-r-10, 10px);
  padding: 7px 10px;
}
.chip {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--orin-border-subtle, currentColor);
  background: var(--orin-surface-2, ButtonFace);
  border-radius: var(--orin-r-pill, 999px);
  padding: 2px 8px;
  font-size: 11px;
}
[data-orin-protected] {
  isolation: isolate;
  position: relative;
  z-index: 1;
  border: 1px solid var(--orin-border-strong, currentColor);
  background-color: var(--orin-surface-1, Canvas);
  color: var(--orin-text-primary, CanvasText);
  border-radius: var(--orin-r-10, 10px);
  padding: 8px 10px;
  font: 400 12px/1.45 var(--orin-font-sans, system-ui, sans-serif);
}
[data-orin-protected] p {
  margin: 3px 0 0;
  color: var(--orin-text-secondary, CanvasText);
}
`

function copyParentTokens(targetRoot: HTMLElement, parentDocument?: Document | null): void {
  const sourceDoc = parentDocument ?? (typeof document !== 'undefined' ? document : null)
  if (!sourceDoc || !sourceDoc.documentElement || typeof getComputedStyle !== 'function') return
  try {
    const computed = getComputedStyle(sourceDoc.documentElement)
    for (const token of COPIED_ORIN_TOKENS) {
      const value = computed.getPropertyValue(token).trim()
      if (value) {
        targetRoot.style.setProperty(token, value)
      }
    }
  } catch {
    // Ignore computed-style errors in restricted environments
  }
}

function createTextElement(
  doc: Document,
  tag: 'div' | 'span' | 'strong' | 'p' | 'section',
  className: string,
  text: string,
): HTMLElement {
  const el = doc.createElement(tag)
  if (className) el.className = className
  el.textContent = text
  return el
}

function createButtonElement(
  doc: Document,
  className: string,
  text: string,
): HTMLButtonElement {
  const el = doc.createElement('button')
  el.type = 'button'
  el.className = className
  el.textContent = text
  return el
}

/**
 * Populates the sandboxed preview iframe document purely via DOM APIs (no HTML string interpolation).
 * Only server-filtered CSS is inserted, via `styleEl.textContent`.
 */
export function populateCssPreviewDocument(doc: Document, options: PopulatePreviewOptions): void {
  const root = doc.documentElement
  const head = doc.head
  const body = doc.body
  if (!root || !head || !body) return

  root.setAttribute('data-custom-theme', 'true')
  root.setAttribute('data-theme', options.variant)
  root.setAttribute('data-accent', options.accent)
  root.setAttribute('data-chat-contrast', 'standard')
  copyParentTokens(root, options.parentDocument)

  // Ensure base stylesheet exists
  let baseStyle = head.querySelector<HTMLStyleElement>('style[data-orin-preview-base]')
  if (!baseStyle) {
    baseStyle = doc.createElement('style')
    baseStyle.setAttribute('data-orin-preview-base', '')
    baseStyle.textContent = BASE_PREVIEW_CSS
    head.appendChild(baseStyle)
  }

  // Always replace filtered CSS via textContent (never innerHTML)
  let filteredStyle = head.querySelector<HTMLStyleElement>('style[data-orin-preview-filtered]')
  if (!filteredStyle) {
    filteredStyle = doc.createElement('style')
    filteredStyle.setAttribute('data-orin-preview-filtered', '')
    head.appendChild(filteredStyle)
  }
  if (filteredStyle.textContent !== options.filteredCss) {
    filteredStyle.textContent = options.filteredCss
  }

  // Rebuild sample elements cleanly via DOM nodes
  while (body.firstChild) {
    body.removeChild(body.firstChild)
  }

  const stage = doc.createElement('div')
  stage.className = 'preview-stage'

  // Buttons row (normal, primary, danger, disabled)
  const buttonRow = doc.createElement('div')
  buttonRow.className = 'preview-row'

  const btnNormal = createButtonElement(doc, 'button button--secondary', options.labels.buttonNormal)
  btnNormal.setAttribute('data-preview-part', 'button')

  const btnPrimary = createButtonElement(doc, 'button button--primary', options.labels.buttonPrimary)
  btnPrimary.setAttribute('data-preview-part', 'button-primary')

  const btnDanger = createButtonElement(doc, 'button button--danger', options.labels.buttonDanger)

  const btnDisabled = createButtonElement(doc, 'button button--quiet', options.labels.buttonDisabled)
  btnDisabled.disabled = true

  const chip = createTextElement(doc, 'span', 'chip', options.labels.chipLabel)
  chip.setAttribute('data-preview-part', 'chip')

  buttonRow.append(btnNormal, btnPrimary, btnDanger, btnDisabled, chip)
  stage.appendChild(buttonRow)

  // Sample card
  const card = doc.createElement('section')
  card.className = 'unified-hub__card'
  card.setAttribute('data-preview-part', 'card')
  card.append(
    createTextElement(doc, 'strong', '', options.labels.cardTitle),
    createTextElement(doc, 'p', '', options.labels.cardBody),
  )
  stage.appendChild(card)

  // Bubbles
  const bubbleUser = createTextElement(doc, 'div', 'bubble bubble--user', options.labels.bubbleUser)
  bubbleUser.setAttribute('data-preview-part', 'bubble-user')
  const bubbleAssistant = createTextElement(
    doc,
    'div',
    'bubble bubble--assistant',
    options.labels.bubbleAssistant,
  )
  bubbleAssistant.setAttribute('data-preview-part', 'bubble-assistant')
  stage.append(bubbleUser, bubbleAssistant)

  // Tool card & composer sample
  const toolCard = doc.createElement('div')
  toolCard.className = 'tool-card'
  toolCard.setAttribute('data-preview-part', 'tool-card')
  toolCard.appendChild(createTextElement(doc, 'strong', '', options.labels.toolCardTitle))
  stage.appendChild(toolCard)

  const composer = createTextElement(doc, 'div', 'chat-input-box', options.labels.composerPlaceholder)
  composer.setAttribute('data-preview-part', 'composer')
  stage.appendChild(composer)

  // Protected surface sample (must remain untouched by filtered CSS)
  const protectedBox = doc.createElement('section')
  protectedBox.setAttribute('data-orin-protected', '')
  protectedBox.setAttribute('data-theme', options.variant)
  protectedBox.setAttribute('data-accent', options.accent)
  protectedBox.setAttribute('data-preview-part', 'protected')
  protectedBox.append(
    createTextElement(doc, 'strong', '', options.labels.protectedTitle),
    createTextElement(doc, 'p', '', options.labels.protectedBody),
  )
  stage.appendChild(protectedBox)

  body.appendChild(stage)
}
