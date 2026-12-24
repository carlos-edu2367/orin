import { useId, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { useI18n, type TranslationKey } from '../../../i18n'
import { deriveTokens } from '../engine/deriveTokens'
import type {
  ThemeAssets,
  ThemeBorder,
  ThemeBubbleShape,
  ThemeDocument,
  ThemeFill,
  ThemeFrame,
  ThemeGradient,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemePartStateStyle,
  ThemeRepeat,
  ThemeShadow,
  ThemeTexture,
  ThemeVariantName,
} from '../engine/types'
import type { ThemeDraftStore } from './contract'
import {
  ALL_PART_NAMES,
  PART_ALLOWED_STATES,
  THEME_BUBBLE_SHAPES,
  clampShadow,
  getPartAllowedProps,
  listImageAssets,
  nextGradientStopPosition,
  pruneEmptyPart,
  sortGradientStops,
} from './editorHelpers'
import { ThemeColorInput } from './ThemeColorInput'
import { ThemeNumericInput } from './ThemeNumericInput'

export interface ThemePartsTabProps {
  store: ThemeDraftStore
  theme: ThemeDocument
  assets: ThemeAssets
  variant: ThemeVariantName
  selectedPart: ThemePartName
  inspectorActive: boolean
  onSelectPart: (part: ThemePartName) => void
  onToggleInspector: () => void
}

const PART_LABEL_KEYS: Record<ThemePartName, TranslationKey> = {
  app: 'themeEditor.parts.names.app',
  sidebar: 'themeEditor.parts.names.sidebar',
  header: 'themeEditor.parts.names.header',
  composer: 'themeEditor.parts.names.composer',
  button: 'themeEditor.parts.names.button',
  'button-primary': 'themeEditor.parts.names.button-primary',
  'icon-button': 'themeEditor.parts.names.icon-button',
  tab: 'themeEditor.parts.names.tab',
  chip: 'themeEditor.parts.names.chip',
  badge: 'themeEditor.parts.names.badge',
  card: 'themeEditor.parts.names.card',
  field: 'themeEditor.parts.names.field',
  modal: 'themeEditor.parts.names.modal',
  popover: 'themeEditor.parts.names.popover',
  'bubble-user': 'themeEditor.parts.names.bubble-user',
  'bubble-assistant': 'themeEditor.parts.names.bubble-assistant',
  'code-block': 'themeEditor.parts.names.code-block',
  'tool-card': 'themeEditor.parts.names.tool-card',
}

const BUBBLE_LABEL_KEYS: Record<ThemeBubbleShape, TranslationKey> = {
  rounded: 'themeEditor.parts.bubbleShapes.rounded',
  square: 'themeEditor.parts.bubbleShapes.square',
  cut: 'themeEditor.parts.bubbleShapes.cut',
  manga: 'themeEditor.parts.bubbleShapes.manga',
  pixel: 'themeEditor.parts.bubbleShapes.pixel',
}

const STATE_LABEL_KEYS: Record<ThemePartState, TranslationKey> = {
  hover: 'themeEditor.parts.stateNames.hover',
  active: 'themeEditor.parts.stateNames.active',
  focus: 'themeEditor.parts.stateNames.focus',
  disabled: 'themeEditor.parts.stateNames.disabled',
}

const BORDER_STYLES: ReadonlyArray<NonNullable<ThemeBorder['style']>> = [
  'none',
  'solid',
  'dashed',
  'dotted',
  'double',
]

const REPEAT_OPTIONS: readonly ThemeRepeat[] = ['repeat', 'repeat-x', 'repeat-y', 'no-repeat']
const FRAME_REPEAT_OPTIONS: ReadonlyArray<NonNullable<ThemeFrame['repeat']>> = [
  'stretch',
  'repeat',
  'round',
  'space',
]

function getFillKind(fill: ThemeFill | undefined): 'inherited' | 'color' | 'gradient' | 'texture' {
  if (fill === undefined) return 'inherited'
  if (typeof fill === 'string') return 'color'
  return fill.type
}

export function ThemePartsTab({
  store,
  theme,
  assets,
  variant,
  selectedPart,
  inspectorActive,
  onSelectPart,
  onToggleInspector,
}: ThemePartsTabProps) {
  const { t } = useI18n()
  const partSelectId = useId()
  const textureFileRef = useRef<HTMLInputElement>(null)
  const frameFileRef = useRef<HTMLInputElement>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [openStates, setOpenStates] = useState<Record<string, boolean>>({})

  const activeVariantData = theme.variants[variant] ?? theme.variants.dark ?? theme.variants.light
  const activeVariantName: ThemeVariantName = theme.variants[variant]
    ? variant
    : theme.variants.dark
      ? 'dark'
      : 'light'

  const effectiveTokens = useMemo(() => {
    if (!activeVariantData) return {}
    try {
      return deriveTokens(activeVariantName, activeVariantData)
    } catch {
      return {}
    }
  }, [activeVariantData, activeVariantName])

  const imageAssets = useMemo(() => listImageAssets(assets), [assets])
  const allowedProps = useMemo(() => new Set(getPartAllowedProps(selectedPart)), [selectedPart])
  const allowedStates = PART_ALLOWED_STATES[selectedPart]
  const currentPart: ThemePart = theme.parts?.[selectedPart] ?? {}
  const fillKind = getFillKind(currentPart.background)

  function updatePart(updater: (part: ThemePart) => ThemePart, group?: string) {
    store.update(
      (doc) => {
        const prevParts = { ...(doc.parts ?? {}) }
        const updated = pruneEmptyPart(updater({ ...(prevParts[selectedPart] ?? {}) }))
        if (updated) {
          prevParts[selectedPart] = updated
        } else {
          delete prevParts[selectedPart]
        }
        const nextDoc = { ...doc }
        if (Object.keys(prevParts).length > 0) {
          nextDoc.parts = prevParts
        } else {
          delete nextDoc.parts
        }
        return nextDoc
      },
      group ? { group } : undefined,
    )
  }

  function updateShapeNumber(field: 'radius' | 'borderWidth' | 'glass', value: number) {
    store.update(
      (doc) => ({
        ...doc,
        shape: {
          ...(doc.shape ?? {}),
          [field]: value,
        },
      }),
      { group: `shape-${field}` },
    )
  }

  function handleBubbleShape(nextShape: string) {
    store.update((doc) => {
      const nextShapeObj = { ...(doc.shape ?? {}) }
      if (!nextShape) {
        delete nextShapeObj.bubble
      } else {
        nextShapeObj.bubble = {
          shape: nextShape as ThemeBubbleShape,
          ...(nextShapeObj.bubble?.tail !== undefined ? { tail: nextShapeObj.bubble.tail } : {}),
        }
      }
      return {
        ...doc,
        shape: Object.keys(nextShapeObj).length > 0 ? nextShapeObj : undefined,
      }
    })
  }

  function handleBubbleTail(nextTail: boolean) {
    store.update((doc) => {
      const currentBubble = doc.shape?.bubble ?? { shape: 'rounded' as ThemeBubbleShape }
      return {
        ...doc,
        shape: {
          ...(doc.shape ?? {}),
          bubble: {
            ...currentBubble,
            tail: nextTail,
          },
        },
      }
    })
  }

  function handleFillKindChange(kind: 'inherited' | 'color' | 'gradient' | 'texture') {
    setUploadError(null)
    if (kind === 'inherited') {
      updatePart((p) => {
        const next = { ...p }
        delete next.background
        return next
      })
      return
    }
    if (kind === 'color') {
      updatePart((p) => ({
        ...p,
        background: 'token:--orin-surface-2',
      }))
      return
    }
    if (kind === 'gradient') {
      const grad: ThemeGradient = {
        type: 'gradient',
        kind: 'linear',
        angle: 135,
        stops: [
          { color: 'token:--orin-surface-1', at: 0 },
          { color: 'token:--orin-surface-2', at: 100 },
        ],
      }
      updatePart((p) => ({ ...p, background: grad }))
      return
    }
    const firstImg = imageAssets[0]
    if (firstImg) {
      const tex: ThemeTexture = {
        type: 'texture',
        image: `asset:${firstImg.sha256}`,
        size: 'cover',
        repeat: 'no-repeat',
      }
      updatePart((p) => ({ ...p, background: tex }))
    } else {
      textureFileRef.current?.click()
    }
  }

  async function handleTextureUpload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setUploadError(null)
    try {
      const { sha256 } = await store.uploadAsset(file)
      const tex: ThemeTexture = {
        type: 'texture',
        image: `asset:${sha256}`,
        size: 'cover',
        repeat: 'no-repeat',
      }
      updatePart((p) => ({ ...p, background: tex }))
    } catch {
      setUploadError(t('themeEditor.parts.uploadError'))
    }
  }

  async function handleFrameUpload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setUploadError(null)
    try {
      const { sha256 } = await store.uploadAsset(file)
      updatePart((p) => ({
        ...p,
        frame: {
          image: `asset:${sha256}`,
          slice: p.frame?.slice ?? [12, 12, 12, 12],
          width: p.frame?.width ?? 8,
          repeat: p.frame?.repeat ?? 'stretch',
        },
      }))
    } catch {
      setUploadError(t('themeEditor.parts.uploadError'))
    }
  }

  function updateGradient(updater: (g: ThemeGradient) => ThemeGradient, group?: string) {
    if (!currentPart.background || typeof currentPart.background === 'string' || currentPart.background.type !== 'gradient') {
      return
    }
    const base = currentPart.background
    const rawNext = updater(base)
    const normalized: ThemeGradient = {
      ...rawNext,
      stops: sortGradientStops(rawNext.stops),
    }
    updatePart((p) => ({ ...p, background: normalized }), group)
  }

  function updateTexture(updater: (tex: ThemeTexture) => ThemeTexture, group?: string) {
    if (!currentPart.background || typeof currentPart.background === 'string' || currentPart.background.type !== 'texture') {
      return
    }
    const base = currentPart.background
    updatePart((p) => ({ ...p, background: updater(base) }), group)
  }

  function updateBorder(updater: (b: ThemeBorder) => ThemeBorder | undefined, group?: string) {
    updatePart((p) => {
      const nextBorder = updater({ ...(p.border ?? {}) })
      const next = { ...p }
      if (nextBorder) {
        next.border = nextBorder
      } else {
        delete next.border
      }
      return next
    }, group)
  }

  function updateShadows(updater: (list: ThemeShadow[]) => ThemeShadow[], group?: string) {
    updatePart((p) => {
      const nextList = updater([...(p.shadow ?? [])])
      const next = { ...p }
      if (nextList.length > 0) {
        next.shadow = nextList
      } else {
        delete next.shadow
      }
      return next
    }, group)
  }

  function updateStateStyle(
    stateName: ThemePartState,
    updater: (st: ThemePartStateStyle) => ThemePartStateStyle,
    group?: string,
  ) {
    updatePart((p) => {
      const nextStates = { ...(p.states ?? {}) }
      nextStates[stateName] = updater({ ...(nextStates[stateName] ?? {}) })
      return { ...p, states: nextStates }
    }, group)
  }

  const shapeRadius = theme.shape?.radius ?? 1
  const shapeBorderWidth = theme.shape?.borderWidth ?? 1
  const shapeGlass = theme.shape?.glass ?? 1
  const bubbleShape = theme.shape?.bubble?.shape ?? ''
  const bubbleTail = theme.shape?.bubble?.tail ?? false

  return (
    <div className="theme-editor__section-stack" data-testid="theme-editor-parts-tab">
      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.parts.globalShapeTitle')}</h4>

        <div className="theme-editor__range-field">
          <div className="theme-editor__row-between">
            <label className="theme-editor__field-label" htmlFor="theme-shape-radius">
              {t('themeEditor.parts.radiusScale')}
            </label>
            <span className="theme-editor__value-badge">{shapeRadius.toFixed(1)}x</span>
          </div>
          <input
            id="theme-shape-radius"
            type="range"
            min={0}
            max={2}
            step={0.1}
            value={shapeRadius}
            data-testid="theme-editor-shape-radius"
            onChange={(e) => updateShapeNumber('radius', Number(e.target.value))}
          />
        </div>

        <div className="theme-editor__range-field">
          <div className="theme-editor__row-between">
            <label className="theme-editor__field-label" htmlFor="theme-shape-border-w">
              {t('themeEditor.parts.borderWidth')}
            </label>
            <span className="theme-editor__value-badge">{`${shapeBorderWidth.toFixed(1)}px`}</span>
          </div>
          <input
            id="theme-shape-border-w"
            type="range"
            min={0}
            max={4}
            step={0.5}
            value={shapeBorderWidth}
            data-testid="theme-editor-shape-border"
            onChange={(e) => updateShapeNumber('borderWidth', Number(e.target.value))}
          />
        </div>

        <div className="theme-editor__range-field">
          <div className="theme-editor__row-between">
            <label className="theme-editor__field-label" htmlFor="theme-shape-glass">
              {t('themeEditor.parts.glassIntensity')}
            </label>
            <span className="theme-editor__value-badge">{shapeGlass.toFixed(1)}x</span>
          </div>
          <input
            id="theme-shape-glass"
            type="range"
            min={0}
            max={2}
            step={0.1}
            value={shapeGlass}
            data-testid="theme-editor-shape-glass"
            onChange={(e) => updateShapeNumber('glass', Number(e.target.value))}
          />
        </div>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.parts.bubbleShape')}</span>
          <div className="theme-editor__pill-grid" role="group" aria-label={t('themeEditor.parts.bubbleShape')}>
            <button
              type="button"
              className={`unified-hub__segmented-btn${bubbleShape === '' ? ' is-active' : ''}`}
              aria-pressed={bubbleShape === ''}
              data-testid="theme-editor-bubble-default"
              onClick={() => handleBubbleShape('')}
            >
              {t('themeEditor.parts.bubbleShapes.default')}
            </button>
            {THEME_BUBBLE_SHAPES.map((bs) => (
              <button
                key={bs}
                type="button"
                className={`unified-hub__segmented-btn${bubbleShape === bs ? ' is-active' : ''}`}
                aria-pressed={bubbleShape === bs}
                data-testid={`theme-editor-bubble-${bs}`}
                onClick={() => handleBubbleShape(bs)}
              >
                {t(BUBBLE_LABEL_KEYS[bs])}
              </button>
            ))}
          </div>
        </div>

        <div className="theme-editor__row-between">
          <span className="theme-editor__field-label">{t('themeEditor.parts.bubbleTail')}</span>
          <button
            type="button"
            role="switch"
            aria-checked={bubbleTail}
            aria-label={t('themeEditor.parts.bubbleTail')}
            className={`orin-pc-switch${bubbleTail ? ' is-on' : ''}`}
            data-testid="theme-editor-bubble-tail"
            onClick={() => handleBubbleTail(!bubbleTail)}
          >
            <span className="orin-pc-switch__thumb" />
          </button>
        </div>
      </div>

      <div className="theme-editor__card">
        <div className="theme-editor__row-between">
          <h4 className="theme-editor__group-title">{t('themeEditor.parts.selectPartTitle')}</h4>
          <button
            type="button"
            className={`button button--quiet theme-editor__compact-btn${inspectorActive ? ' is-active' : ''}`}
            aria-pressed={inspectorActive}
            data-testid="theme-editor-pick-in-app"
            onClick={onToggleInspector}
          >
            {inspectorActive
              ? t('themeEditor.actions.pickingInApp')
              : t('themeEditor.actions.pickInApp')}
          </button>
        </div>

        <div className="theme-editor__row-gap">
          <label className="theme-editor__sr-only" htmlFor={partSelectId}>
            {t('themeEditor.parts.partLabel')}
          </label>
          <select
            id={partSelectId}
            className="unified-hub__select theme-editor__select"
            value={selectedPart}
            data-testid="theme-editor-part-select"
            onChange={(e) => onSelectPart(e.target.value as ThemePartName)}
          >
            {ALL_PART_NAMES.map((partName) => (
              <option key={partName} value={partName}>
                {t(PART_LABEL_KEYS[partName])}
              </option>
            ))}
          </select>

          {theme.parts?.[selectedPart] && (
            <button
              type="button"
              className="onboarding-link-btn theme-editor__mini-link"
              data-testid="theme-editor-reset-part"
              onClick={() => updatePart(() => ({}))}
            >
              {t('themeEditor.parts.resetPart')}
            </button>
          )}
        </div>

        <input
          ref={textureFileRef}
          type="file"
          accept="image/png,image/webp,image/jpeg,image/gif"
          className="theme-editor__sr-only"
          onChange={(e) => void handleTextureUpload(e)}
        />
        <input
          ref={frameFileRef}
          type="file"
          accept="image/png,image/webp,image/jpeg,image/gif"
          className="theme-editor__sr-only"
          onChange={(e) => void handleFrameUpload(e)}
        />
        {uploadError && (
          <p className="theme-editor__error-inline" role="alert">
            {uploadError}
          </p>
        )}

        {allowedProps.has('background') && (
          <div className="theme-editor__subcard">
            <span className="theme-editor__field-label">{t('themeEditor.parts.background')}</span>
            <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.parts.background')}>
              {(['inherited', 'color', 'gradient', 'texture'] as const).map((kind) => (
                <button
                  key={kind}
                  type="button"
                  className={`unified-hub__segmented-btn${fillKind === kind ? ' is-active' : ''}`}
                  aria-pressed={fillKind === kind}
                  data-testid={`theme-editor-part-bg-${kind}`}
                  onClick={() => handleFillKindChange(kind)}
                >
                  {t(`themeEditor.parts.backgroundKinds.${kind}` as TranslationKey)}
                </button>
              ))}
            </div>

            {fillKind === 'color' && typeof currentPart.background === 'string' && (
              <ThemeColorInput
                label={t('themeEditor.parts.background')}
                value={currentPart.background}
                derivedTokens={effectiveTokens}
                allowToken
                onChange={(next, isDrag) => {
                  if (next) {
                    updatePart(
                      (p) => ({ ...p, background: next }),
                      isDrag ? `part-${selectedPart}-bg` : undefined,
                    )
                  }
                }}
              />
            )}

            {fillKind === 'gradient' &&
              currentPart.background &&
              typeof currentPart.background !== 'string' &&
              currentPart.background.type === 'gradient' && (
                <div className="theme-editor__sub-stack">
                  <div className="theme-editor__row-gap">
                    <button
                      type="button"
                      className={`unified-hub__segmented-btn${currentPart.background.kind === 'linear' ? ' is-active' : ''}`}
                      onClick={() => updateGradient((g) => ({ ...g, kind: 'linear' }))}
                    >
                      {t('themeEditor.parts.gradientLinear')}
                    </button>
                    <button
                      type="button"
                      className={`unified-hub__segmented-btn${currentPart.background.kind === 'radial' ? ' is-active' : ''}`}
                      onClick={() => updateGradient((g) => ({ ...g, kind: 'radial' }))}
                    >
                      {t('themeEditor.parts.gradientRadial')}
                    </button>
                  </div>

                  {currentPart.background.kind === 'linear' && (
                    <div className="theme-editor__range-field">
                      <div className="theme-editor__row-between">
                        <span className="theme-editor__field-label">{t('themeEditor.parts.gradientAngle')}</span>
                        <span className="theme-editor__value-badge">
                          {currentPart.background.angle ?? 135}°
                        </span>
                      </div>
                      <input
                        type="range"
                        min={0}
                        max={360}
                        step={5}
                        value={currentPart.background.angle ?? 135}
                        aria-label={t('themeEditor.parts.gradientAngle')}
                        onChange={(e) =>
                          updateGradient(
                            (g) => ({ ...g, angle: Number(e.target.value) }),
                            `part-${selectedPart}-grad-angle`,
                          )
                        }
                      />
                    </div>
                  )}

                  {currentPart.background.stops.map((stop, idx) => (
                    <div key={idx} className="theme-editor__stop-row">
                      <ThemeColorInput
                        label={`${t('themeEditor.parts.gradientStops')} ${idx + 1}`}
                        value={stop.color}
                        derivedTokens={effectiveTokens}
                        allowToken
                        onChange={(next, isDrag) => {
                          if (!next) return
                          updateGradient(
                            (g) => ({
                              ...g,
                              stops: g.stops.map((s, i) => (i === idx ? { ...s, color: next } : s)),
                            }),
                            isDrag ? `part-${selectedPart}-stop-${idx}` : undefined,
                          )
                        }}
                      />
                      <div className="theme-editor__row-gap">
                        <ThemeNumericInput
                          min={0}
                          max={100}
                          value={stop.at}
                          fallback={0}
                          ariaLabel={`${t('themeEditor.parts.gradientStops')} ${idx + 1} %`}
                          onCommit={(nextAt) => {
                            const at = nextAt ?? 0
                            updateGradient((g) => ({
                              ...g,
                              stops: g.stops.map((s, i) => (i === idx ? { ...s, at } : s)),
                            }))
                          }}
                        />
                        {currentPart.background &&
                          typeof currentPart.background !== 'string' &&
                          currentPart.background.type === 'gradient' &&
                          currentPart.background.stops.length > 2 && (
                            <button
                              type="button"
                              className="onboarding-link-btn theme-editor__mini-link"
                              onClick={() =>
                                updateGradient((g) => ({
                                  ...g,
                                  stops: g.stops.filter((_, i) => i !== idx),
                                }))
                              }
                            >
                              {t('themeEditor.actions.remove')}
                            </button>
                          )}
                      </div>
                    </div>
                  ))}

                  {currentPart.background.stops.length < 4 && (
                    <button
                      type="button"
                      className="button button--quiet theme-editor__compact-btn"
                      onClick={() =>
                        updateGradient((g) => ({
                          ...g,
                          stops: [
                            ...g.stops,
                            { color: 'token:--orin-accent-bg', at: nextGradientStopPosition(g.stops) },
                          ],
                        }))
                      }
                    >
                      {t('themeEditor.parts.gradientAddStop')}
                    </button>
                  )}
                </div>
              )}

            {fillKind === 'texture' &&
              currentPart.background &&
              typeof currentPart.background !== 'string' &&
              currentPart.background.type === 'texture' && (
                <div className="theme-editor__sub-stack">
                  <div className="theme-editor__row-gap">
                    <select
                      className="unified-hub__select theme-editor__select"
                      value={currentPart.background.image}
                      aria-label={t('themeEditor.parts.textureImage')}
                      onChange={(e) => updateTexture((tex) => ({ ...tex, image: e.target.value }))}
                    >
                      {imageAssets.map((img) => (
                        <option key={img.sha256} value={`asset:${img.sha256}`}>
                          {img.name}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="button button--quiet theme-editor__compact-btn"
                      onClick={() => textureFileRef.current?.click()}
                    >
                      {t('themeEditor.parts.textureUpload')}
                    </button>
                  </div>

                  <ThemeColorInput
                    label={t('themeEditor.parts.textureFallbackColor')}
                    value={currentPart.background.color}
                    derivedTokens={effectiveTokens}
                    allowToken
                    allowClear
                    onChange={(next, isDrag) =>
                      updateTexture(
                        (tex) => {
                          const updated = { ...tex }
                          if (next) updated.color = next
                          else delete updated.color
                          return updated
                        },
                        isDrag ? `part-${selectedPart}-tex-color` : undefined,
                      )
                    }
                  />

                  <div className="theme-editor__grid-2">
                    <div className="theme-editor__field-col">
                      <span className="theme-editor__field-label">{t('themeEditor.parts.textureRepeat')}</span>
                      <select
                        className="unified-hub__select theme-editor__select"
                        value={currentPart.background.repeat ?? 'repeat'}
                        aria-label={t('themeEditor.parts.textureRepeat')}
                        onChange={(e) =>
                          updateTexture((tex) => ({
                            ...tex,
                            repeat: e.target.value as ThemeRepeat,
                          }))
                        }
                      >
                        {REPEAT_OPTIONS.map((rep) => (
                          <option key={rep} value={rep}>
                            {t(`themeEditor.parts.repeat.${rep}` as TranslationKey)}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="theme-editor__field-col">
                      <span className="theme-editor__field-label">{t('themeEditor.parts.textureSize')}</span>
                      <select
                        className="unified-hub__select theme-editor__select"
                        value={
                          typeof currentPart.background.size === 'number'
                            ? 'px'
                            : (currentPart.background.size ?? 'cover')
                        }
                        aria-label={t('themeEditor.parts.textureSize')}
                        onChange={(e) => {
                          const val = e.target.value
                          updateTexture((tex) => ({
                            ...tex,
                            size: val === 'px' ? 128 : (val as 'cover' | 'contain'),
                          }))
                        }}
                      >
                        <option value="cover">{t('themeEditor.parts.textureSizeCover')}</option>
                        <option value="contain">{t('themeEditor.parts.textureSizeContain')}</option>
                        <option value="px">{t('themeEditor.parts.textureSizePx')}</option>
                      </select>
                    </div>
                  </div>

                  {typeof currentPart.background.size === 'number' && (
                    <ThemeNumericInput
                      min={8}
                      max={1024}
                      integer
                      value={currentPart.background.size}
                      fallback={64}
                      ariaLabel={t('themeEditor.parts.textureSizePx')}
                      onCommit={(px) => {
                        updateTexture((tex) => ({ ...tex, size: px ?? 64 }))
                      }}
                    />
                  )}
                </div>
              )}
          </div>
        )}

        {allowedProps.has('color') && (
          <ThemeColorInput
            label={t('themeEditor.parts.textColor')}
            value={currentPart.color}
            derivedTokens={effectiveTokens}
            allowToken
            allowClear
            onChange={(next, isDrag) =>
              updatePart(
                (p) => {
                  const updated = { ...p }
                  if (next) updated.color = next
                  else delete updated.color
                  return updated
                },
                isDrag ? `part-${selectedPart}-color` : undefined,
              )
            }
          />
        )}

        {allowedProps.has('radius') && (
          <div className="theme-editor__range-field" data-testid="theme-editor-part-radius-control">
            <div className="theme-editor__row-between">
              <span className="theme-editor__field-label">{t('themeEditor.parts.radius')}</span>
              <div className="theme-editor__row-gap">
                <span className="theme-editor__value-badge">
                  {currentPart.radius !== undefined ? `${currentPart.radius}px` : '—'}
                </span>
                {currentPart.radius !== undefined && (
                  <button
                    type="button"
                    className="onboarding-link-btn theme-editor__mini-link"
                    onClick={() =>
                      updatePart((p) => {
                        const next = { ...p }
                        delete next.radius
                        return next
                      })
                    }
                  >
                    {t('themeEditor.actions.clear')}
                  </button>
                )}
              </div>
            </div>
            <input
              type="range"
              min={0}
              max={64}
              step={1}
              value={currentPart.radius ?? 12}
              aria-label={t('themeEditor.parts.radius')}
              onChange={(e) =>
                updatePart(
                  (p) => ({ ...p, radius: Number(e.target.value) }),
                  `part-${selectedPart}-radius`,
                )
              }
            />
          </div>
        )}

        {allowedProps.has('border') && (
          <div className="theme-editor__subcard" data-testid="theme-editor-part-border-control">
            <span className="theme-editor__field-label">{t('themeEditor.parts.border')}</span>
            <div className="theme-editor__grid-2">
              <select
                className="unified-hub__select theme-editor__select"
                value={currentPart.border?.style ?? ''}
                aria-label={t('themeEditor.parts.borderStyle')}
                onChange={(e) => {
                  const style = e.target.value
                  updateBorder((b) => {
                    if (!style) return undefined
                    return { ...b, style: style as ThemeBorder['style'] }
                  })
                }}
              >
                <option value="">{t('themeEditor.parts.borderStyles.inherited')}</option>
                {BORDER_STYLES.map((st) => (
                  <option key={st} value={st}>
                    {t(`themeEditor.parts.borderStyles.${st}` as TranslationKey)}
                  </option>
                ))}
              </select>

              <ThemeNumericInput
                min={0}
                max={8}
                step={0.5}
                allowEmpty
                value={currentPart.border?.width}
                placeholder={t('themeEditor.parts.borderWidthPx')}
                ariaLabel={t('themeEditor.parts.borderWidthPx')}
                onCommit={(nextWidth) => {
                  updateBorder((b) => {
                    const next = { ...b }
                    if (nextWidth === undefined) {
                      delete next.width
                    } else {
                      next.width = nextWidth
                    }
                    return next
                  })
                }}
              />
            </div>

            <ThemeColorInput
              label={t('themeEditor.parts.borderColor')}
              value={currentPart.border?.color}
              derivedTokens={effectiveTokens}
              allowToken
              allowClear
              onChange={(next, isDrag) =>
                updateBorder(
                  (b) => {
                    const updated = { ...b }
                    if (next) updated.color = next
                    else delete updated.color
                    return updated
                  },
                  isDrag ? `part-${selectedPart}-border-color` : undefined,
                )
              }
            />
          </div>
        )}

        {allowedProps.has('shadow') && (
          <div className="theme-editor__subcard" data-testid="theme-editor-part-shadow-control">
            <div className="theme-editor__row-between">
              <span className="theme-editor__field-label">{t('themeEditor.parts.shadows')}</span>
              {(currentPart.shadow?.length ?? 0) < 3 && (
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  onClick={() =>
                    updateShadows((list) => [
                      ...list,
                      { x: 0, y: 4, blur: 12, spread: 0, color: '#00000044' },
                    ])
                  }
                >
                  {t('themeEditor.parts.shadowAdd')}
                </button>
              )}
            </div>

            {(currentPart.shadow ?? []).map((sh, idx) => (
              <div key={idx} className="theme-editor__shadow-item">
                <div className="theme-editor__grid-4">
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.shadowX')}</span>
                    <ThemeNumericInput
                      min={-24}
                      max={24}
                      value={sh.x}
                      fallback={0}
                      onCommit={(nextX) =>
                        updateShadows((list) =>
                          list.map((item, i) =>
                            i === idx
                              ? clampShadow({ ...item, x: nextX ?? 0 }, 'x')
                              : item,
                          ),
                        )
                      }
                    />
                  </label>
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.shadowY')}</span>
                    <ThemeNumericInput
                      min={-24}
                      max={24}
                      value={sh.y}
                      fallback={0}
                      onCommit={(nextY) =>
                        updateShadows((list) =>
                          list.map((item, i) =>
                            i === idx
                              ? clampShadow({ ...item, y: nextY ?? 0 }, 'y')
                              : item,
                          ),
                        )
                      }
                    />
                  </label>
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.shadowBlur')}</span>
                    <ThemeNumericInput
                      min={0}
                      max={24}
                      value={sh.blur}
                      fallback={0}
                      onCommit={(nextBlur) =>
                        updateShadows((list) =>
                          list.map((item, i) =>
                            i === idx
                              ? clampShadow({ ...item, blur: nextBlur ?? 0 }, 'blur')
                              : item,
                          ),
                        )
                      }
                    />
                  </label>
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.shadowSpread')}</span>
                    <ThemeNumericInput
                      min={-24}
                      max={24}
                      value={sh.spread ?? 0}
                      fallback={0}
                      onCommit={(nextSpread) =>
                        updateShadows((list) =>
                          list.map((item, i) =>
                            i === idx
                              ? clampShadow({ ...item, spread: nextSpread ?? 0 }, 'spread')
                              : item,
                          ),
                        )
                      }
                    />
                  </label>
                </div>

                <ThemeColorInput
                  label={`${t('themeEditor.parts.shadows')} ${idx + 1}`}
                  value={sh.color}
                  derivedTokens={effectiveTokens}
                  allowToken
                  onChange={(next, isDrag) => {
                    if (!next) return
                    updateShadows(
                      (list) => list.map((item, i) => (i === idx ? { ...item, color: next } : item)),
                      isDrag ? `part-${selectedPart}-shadow-${idx}` : undefined,
                    )
                  }}
                />

                <div className="theme-editor__row-between">
                  <label className="theme-editor__checkbox-label">
                    <input
                      type="checkbox"
                      checked={Boolean(sh.inset)}
                      onChange={(e) =>
                        updateShadows((list) =>
                          list.map((item, i) =>
                            i === idx
                              ? clampShadow({ ...item, inset: e.target.checked }, 'inset')
                              : item,
                          ),
                        )
                      }
                    />
                    <span>{t('themeEditor.parts.shadowInset')}</span>
                  </label>

                  <button
                    type="button"
                    className="onboarding-link-btn theme-editor__mini-link"
                    onClick={() => updateShadows((list) => list.filter((_, i) => i !== idx))}
                  >
                    {t('themeEditor.actions.remove')}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {allowedProps.has('frame') && (
          <div className="theme-editor__subcard" data-testid="theme-editor-part-frame-control">
            <div className="theme-editor__row-between">
              <span className="theme-editor__field-label">{t('themeEditor.parts.frame')}</span>
              {currentPart.frame ? (
                <button
                  type="button"
                  className="onboarding-link-btn theme-editor__mini-link"
                  onClick={() =>
                    updatePart((p) => {
                      const next = { ...p }
                      delete next.frame
                      return next
                    })
                  }
                >
                  {t('themeEditor.actions.remove')}
                </button>
              ) : (
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  onClick={() => {
                    const first = imageAssets[0]
                    if (first) {
                      updatePart((p) => ({
                        ...p,
                        frame: {
                          image: `asset:${first.sha256}`,
                          slice: [12, 12, 12, 12],
                          width: 8,
                          repeat: 'stretch',
                        },
                      }))
                    } else {
                      frameFileRef.current?.click()
                    }
                  }}
                >
                  {t('themeEditor.parts.frameEnable')}
                </button>
              )}
            </div>

            {currentPart.frame && (
              <div className="theme-editor__sub-stack">
                <div className="theme-editor__row-gap">
                  <select
                    className="unified-hub__select theme-editor__select"
                    value={currentPart.frame.image}
                    aria-label={t('themeEditor.parts.frameImage')}
                    onChange={(e) =>
                      updatePart((p) => ({
                        ...p,
                        frame: p.frame ? { ...p.frame, image: e.target.value } : undefined,
                      }))
                    }
                  >
                    {imageAssets.map((img) => (
                      <option key={img.sha256} value={`asset:${img.sha256}`}>
                        {img.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="button button--quiet theme-editor__compact-btn"
                    onClick={() => frameFileRef.current?.click()}
                  >
                    {t('themeEditor.parts.textureUpload')}
                  </button>
                </div>

                <div className="theme-editor__grid-2">
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.frameWidth')}</span>
                    <ThemeNumericInput
                      min={1}
                      max={32}
                      value={currentPart.frame.width}
                      fallback={1}
                      onCommit={(nextWidth) => {
                        const width = nextWidth ?? 1
                        updatePart((p) => ({
                          ...p,
                          frame: p.frame ? { ...p.frame, width } : undefined,
                        }))
                      }}
                    />
                  </label>
                  <label className="theme-editor__mini-field">
                    <span>{t('themeEditor.parts.frameRepeat')}</span>
                    <select
                      className="unified-hub__select theme-editor__select"
                      value={currentPart.frame.repeat ?? 'stretch'}
                      onChange={(e) =>
                        updatePart((p) => ({
                          ...p,
                          frame: p.frame
                            ? { ...p.frame, repeat: e.target.value as ThemeFrame['repeat'] }
                            : undefined,
                        }))
                      }
                    >
                      {FRAME_REPEAT_OPTIONS.map((rep) => (
                        <option key={rep} value={rep}>
                          {t(`themeEditor.parts.frameRepeats.${rep}` as TranslationKey)}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <span className="theme-editor__field-label">{t('themeEditor.parts.frameSlice')}</span>
                <div className="theme-editor__grid-4">
                  {[0, 1, 2, 3].map((sideIdx) => (
                    <ThemeNumericInput
                      key={sideIdx}
                      min={0}
                      max={1024}
                      integer
                      value={currentPart.frame!.slice[sideIdx]}
                      fallback={0}
                      ariaLabel={`${t('themeEditor.parts.frameSlice')} ${sideIdx + 1}`}
                      onCommit={(nextVal) => {
                        const val = nextVal ?? 0
                        updatePart((p) => {
                          if (!p.frame) return p
                          const slice: [number, number, number, number] = [...p.frame.slice]
                          slice[sideIdx] = val
                          return { ...p, frame: { ...p.frame, slice } }
                        })
                      }}
                    />
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {allowedStates.length > 0 && (
          <div className="theme-editor__subcard" data-testid="theme-editor-part-states-control">
            <span className="theme-editor__field-label">{t('themeEditor.parts.states')}</span>
            <div className="theme-editor__accordion-list">
              {allowedStates.map((stateName) => {
                const stateKey = `${selectedPart}:${stateName}`
                const isOpen = Boolean(openStates[stateKey])
                const st = currentPart.states?.[stateName] ?? {}
                const isFocus = stateName === 'focus'

                return (
                  <div key={stateName} className="theme-editor__accordion-item">
                    <button
                      type="button"
                      className="unified-settings-accordion__trigger theme-editor__accordion-trigger"
                      aria-expanded={isOpen}
                      data-testid={`theme-editor-state-${stateName}`}
                      onClick={() =>
                        setOpenStates((prev) => ({ ...prev, [stateKey]: !prev[stateKey] }))
                      }
                    >
                      <span>{t(STATE_LABEL_KEYS[stateName])}</span>
                    </button>

                    {isOpen && (
                      <div className="theme-editor__accordion-body">
                        {isFocus && (
                          <p className="theme-editor__hint">{t('themeEditor.parts.stateFocusNote')}</p>
                        )}
                        <ThemeColorInput
                          label={t('themeEditor.parts.background')}
                          value={typeof st.background === 'string' ? st.background : undefined}
                          derivedTokens={effectiveTokens}
                          allowToken
                          allowClear
                          onChange={(next, isDrag) =>
                            updateStateStyle(
                              stateName,
                              (cur) => {
                                const updated = { ...cur }
                                if (next) updated.background = next
                                else delete updated.background
                                return updated
                              },
                              isDrag ? `part-${selectedPart}-${stateName}-bg` : undefined,
                            )
                          }
                        />
                        <ThemeColorInput
                          label={t('themeEditor.parts.textColor')}
                          value={st.color}
                          derivedTokens={effectiveTokens}
                          allowToken
                          allowClear
                          onChange={(next, isDrag) =>
                            updateStateStyle(
                              stateName,
                              (cur) => {
                                const updated = { ...cur }
                                if (next) updated.color = next
                                else delete updated.color
                                return updated
                              },
                              isDrag ? `part-${selectedPart}-${stateName}-color` : undefined,
                            )
                          }
                        />
                        {!isFocus && (
                          <ThemeColorInput
                            label={t('themeEditor.parts.borderColor')}
                            value={st.borderColor}
                            derivedTokens={effectiveTokens}
                            allowToken
                            allowClear
                            onChange={(next, isDrag) =>
                              updateStateStyle(
                                stateName,
                                (cur) => {
                                  const updated = { ...cur }
                                  if (next) updated.borderColor = next
                                  else delete updated.borderColor
                                  return updated
                                },
                                isDrag ? `part-${selectedPart}-${stateName}-border` : undefined,
                              )
                            }
                          />
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
