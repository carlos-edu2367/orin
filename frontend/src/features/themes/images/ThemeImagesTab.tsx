import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from 'react'
import { useI18n, type TranslationKey } from '../../../i18n'
import type { ThemeDraftSnapshot, ThemeDraftStore } from '../editor/contract'
import { isValidOpaqueHex } from '../engine/color'
import type {
  ThemeBackgroundImage,
  ThemeBackgroundSlot,
  ThemeBlur,
  ThemeDocument,
  ThemeFigureImage,
  ThemeFigureSlot,
  ThemeImages,
  ThemeRepeat,
  ThemeVariantName,
} from '../engine/types'
import type { ThemeImageSlot } from '../protectedSurfaces'
import { StickerMotionControls } from './StickerMotionControls'
import {
  IMAGE_BLUR_OPTIONS,
  IMAGE_FIT_OPTIONS,
  IMAGE_REPEAT_OPTIONS,
  IMAGE_SLOT_DEFINITIONS,
  STICKER_DEFAULT_SIZE,
  STICKER_MAX_SIZE,
  STICKER_MIN_SIZE,
  buildThemeAssetUrl,
  classifyUploadError,
  extractAssetSha,
  formatAssetBytes,
  isBackgroundSlot,
  isStickerSlot,
  validateImageFile,
  type ImageFitOption,
  type ImageSlotDefinition,
  type ImageSlotKind,
  type ImageUploadErrorCode,
} from './slots'
import {
  DEFAULT_VEIL_COLOR,
  calculateAutoVeil,
  evaluateVeilContrast,
} from './veil'
import './themeImagesTab.css'

export interface ThemeImagesTabProps {
  store: ThemeDraftStore
  snapshot: ThemeDraftSnapshot
  variant: ThemeVariantName
  focusSlot?: string
}

const GROUPS: readonly { readonly kind: ImageSlotKind; readonly titleKey: TranslationKey }[] = [
  { kind: 'background', titleKey: 'themeImages.groups.backgrounds' },
  { kind: 'figure', titleKey: 'themeImages.groups.figures' },
  { kind: 'sticker', titleKey: 'themeImages.groups.stickers' },
] as const

function cloneImagesWithout(images: ThemeImages | undefined, slot: ThemeImageSlot): ThemeImages | undefined {
  if (!images) return undefined
  const next: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(images)) {
    if (k !== slot && v !== undefined) {
      next[k] = v
    }
  }
  return Object.keys(next).length > 0 ? (next as ThemeImages) : undefined
}

function defaultCustomHexForVariant(theme: ThemeDocument, variant: ThemeVariantName): string {
  const active = theme.variants[variant] ?? theme.variants.dark ?? theme.variants.light
  return active?.palette.background ?? '#101014'
}

export function ThemeImagesTab({
  store,
  snapshot,
  variant,
  focusSlot,
}: ThemeImagesTabProps) {
  const { t } = useI18n()
  const [uploadingSlot, setUploadingSlot] = useState<ThemeImageSlot | null>(null)
  const [dragOverSlot, setDragOverSlot] = useState<ThemeImageSlot | null>(null)
  const [slotErrors, setSlotErrors] = useState<Partial<Record<ThemeImageSlot, ImageUploadErrorCode>>>({})
  const [localPreviews, setLocalPreviews] = useState<Partial<Record<ThemeImageSlot, string>>>({})
  const fileInputsRef = useRef<Partial<Record<ThemeImageSlot, HTMLInputElement | null>>>({})
  const cardRefs = useRef<Partial<Record<ThemeImageSlot, HTMLElement | null>>>({})
  const localPreviewsRef = useRef(localPreviews)
  localPreviewsRef.current = localPreviews

  useEffect(() => {
    return () => {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        for (const url of Object.values(localPreviewsRef.current)) {
          if (url) URL.revokeObjectURL(url)
        }
      }
    }
  }, [])

  useEffect(() => {
    if (!focusSlot) return
    const card = cardRefs.current[focusSlot as ThemeImageSlot]
    if (card && typeof card.scrollIntoView === 'function') {
      card.scrollIntoView({ block: 'nearest' })
    }
  }, [focusSlot])

  const theme = snapshot.theme
  const slotsByGroup = useMemo(() => {
    const map: Record<ImageSlotKind, ImageSlotDefinition[]> = {
      background: [],
      figure: [],
      sticker: [],
    }
    for (const def of IMAGE_SLOT_DEFINITIONS) {
      map[def.kind].push(def)
    }
    return map
  }, [])

  if (!theme) return null

  const clearSlotError = (slot: ThemeImageSlot) => {
    setSlotErrors((prev) => {
      if (!prev[slot]) return prev
      const next = { ...prev }
      delete next[slot]
      return next
    })
  }

  const handleUploadFile = async (slot: ThemeImageSlot, file: File | undefined | null) => {
    if (!file) return
    const validationError = validateImageFile(file)
    if (validationError) {
      setSlotErrors((prev) => ({ ...prev, [slot]: validationError }))
      return
    }

    clearSlotError(slot)
    setUploadingSlot(slot)

    let objectUrl: string | null = null
    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      try {
        objectUrl = URL.createObjectURL(file)
      } catch {
        objectUrl = null
      }
    }

    try {
      const { sha256, info } = await store.uploadAsset(file)
      if (objectUrl) {
        setLocalPreviews((prev) => {
          const old = prev[slot]
          if (old && typeof URL.revokeObjectURL === 'function') {
            URL.revokeObjectURL(old)
          }
          return { ...prev, [slot]: objectUrl! }
        })
      }

      store.update((current) => {
        const ref = `asset:${sha256}`
        if (isBackgroundSlot(slot)) {
          const existing = current.images?.[slot]
          const opacity = existing?.opacity ?? 1
          const auto = calculateAutoVeil({
            luma: info.luma,
            variants: current.variants,
            veilColor: DEFAULT_VEIL_COLOR,
            imageOpacity: opacity,
          })
          const nextEntry: ThemeBackgroundImage = {
            image: ref,
            fit: existing?.fit ?? 'cover',
            position: existing?.position ?? { x: 50, y: 50 },
            repeat: existing?.repeat ?? 'no-repeat',
            opacity,
            blur: existing?.blur ?? 0,
            veil: {
              color: auto.recommendedColor,
              strength: auto.recommendedStrength,
            },
          }
          return {
            ...current,
            images: {
              ...current.images,
              [slot]: nextEntry,
            },
          }
        }

        if (isStickerSlot(slot)) {
          const existing = current.images?.[slot]
          const nextEntry: ThemeFigureImage = {
            image: ref,
            opacity: existing?.opacity ?? 1,
            maxSize: existing?.maxSize ?? STICKER_DEFAULT_SIZE,
          }
          return {
            ...current,
            images: {
              ...current.images,
              [slot]: nextEntry,
            },
          }
        }

        const existing = current.images?.[slot as ThemeFigureSlot]
        const nextEntry: ThemeFigureImage = {
          image: ref,
          opacity: existing?.opacity ?? 1,
        }
        return {
          ...current,
          images: {
            ...current.images,
            [slot]: nextEntry,
          },
        }
      })
    } catch (err) {
      if (objectUrl && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(objectUrl)
      }
      setSlotErrors((prev) => ({ ...prev, [slot]: classifyUploadError(err) }))
    } finally {
      setUploadingSlot((current) => (current === slot ? null : current))
    }
  }

  const handleInputChange = (slot: ThemeImageSlot, event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    void handleUploadFile(slot, file)
  }

  const handleDrop = (slot: ThemeImageSlot, event: DragEvent<HTMLElement>) => {
    event.preventDefault()
    setDragOverSlot((current) => (current === slot ? null : current))
    const file = event.dataTransfer?.files?.[0]
    void handleUploadFile(slot, file)
  }

  const handleRemove = (slot: ThemeImageSlot) => {
    clearSlotError(slot)
    setLocalPreviews((prev) => {
      const old = prev[slot]
      if (!old) return prev
      if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(old)
      const next = { ...prev }
      delete next[slot]
      return next
    })
    store.update((current) => {
      const nextImages = cloneImagesWithout(current.images, slot)
      if (!nextImages) {
        const rest = { ...current }
        delete rest.images
        return rest
      }
      return { ...current, images: nextImages }
    })
  }

  const updateBackground = (
    slot: ThemeBackgroundSlot,
    updater: (entry: ThemeBackgroundImage) => ThemeBackgroundImage,
    group?: string,
  ) => {
    store.update(
      (current) => {
        const existing = current.images?.[slot]
        if (!existing) return current
        return {
          ...current,
          images: {
            ...current.images,
            [slot]: updater(existing),
          },
        }
      },
      group ? { group } : undefined,
    )
  }

  const updateFigure = (
    slot: ThemeFigureSlot,
    updater: (entry: ThemeFigureImage) => ThemeFigureImage,
    group?: string,
  ) => {
    store.update(
      (current) => {
        const existing = current.images?.[slot]
        if (!existing) return current
        return {
          ...current,
          images: {
            ...current.images,
            [slot]: updater(existing),
          },
        }
      },
      group ? { group } : undefined,
    )
  }

  const handleAdjustVeil = (slot: ThemeBackgroundSlot) => {
    const entry = theme.images?.[slot]
    if (!entry) return
    const sha = extractAssetSha(entry.image)
    const info = sha ? snapshot.assets[sha] : undefined
    const currentVeilColor = entry.veil?.color ?? DEFAULT_VEIL_COLOR
    const result = calculateAutoVeil({
      luma: info?.luma,
      variants: theme.variants,
      veilColor: currentVeilColor,
      imageOpacity: entry.opacity ?? 1,
    })

    updateBackground(slot, (prev) => ({
      ...prev,
      veil: {
        color: result.achievable ? result.color : result.recommendedColor,
        strength: result.achievable ? result.strength : result.recommendedStrength,
      },
    }))
  }

  return (
    <div className="theme-images" data-testid="theme-images-tab">
      <p className="theme-images__intro">{t('themeImages.intro')}</p>

      {GROUPS.map((group) => (
        <section key={group.kind} className="theme-images__group" aria-label={t(group.titleKey)}>
          <h3 className="theme-images__group-title">{t(group.titleKey)}</h3>

          {slotsByGroup[group.kind].map((def) => {
            const { slot, kind } = def
            const entry = theme.images?.[slot]
            const sha = extractAssetSha(entry?.image)
            const assetInfo = sha ? snapshot.assets[sha] : undefined
            const slotLabel = t(`themeImages.slots.${slot}.label`)
            const slotDesc = t(`themeImages.slots.${slot}.description`)
            const isFocused = focusSlot === slot
            const isUploading = uploadingSlot === slot
            const isDragOver = dragOverSlot === slot
            const errorCode = slotErrors[slot]

            const thumbUrl = assetInfo
              ? buildThemeAssetUrl(snapshot.themeId, assetInfo.name)
              : localPreviews[slot]

            const bgEntry = isBackgroundSlot(slot)
              ? (entry as ThemeBackgroundImage | undefined)
              : undefined
            const figEntry = !isBackgroundSlot(slot)
              ? (entry as ThemeFigureImage | undefined)
              : undefined

            const veilEval = bgEntry
              ? evaluateVeilContrast({
                  luma: assetInfo?.luma,
                  variants: theme.variants,
                  veilColor: bgEntry.veil?.color ?? DEFAULT_VEIL_COLOR,
                  strength: bgEntry.veil?.strength ?? 0,
                  imageOpacity: bgEntry.opacity ?? 1,
                })
              : null

            const veilAutoCheck = bgEntry
              ? calculateAutoVeil({
                  luma: assetInfo?.luma,
                  variants: theme.variants,
                  veilColor: bgEntry.veil?.color ?? DEFAULT_VEIL_COLOR,
                  imageOpacity: bgEntry.opacity ?? 1,
                })
              : null

            const isThemeBgVeil = !bgEntry?.veil?.color || bgEntry.veil.color === DEFAULT_VEIL_COLOR
            const customVeilHex = bgEntry?.veil?.color && isValidOpaqueHex(bgEntry.veil.color)
              ? bgEntry.veil.color
              : defaultCustomHexForVariant(theme, variant)

            return (
              <article
                key={slot}
                ref={(node) => {
                  cardRefs.current[slot] = node
                }}
                className="theme-images__card"
                data-testid={`image-slot-${slot}`}
                data-focused={isFocused ? 'true' : undefined}
                data-drag-over={isDragOver ? 'true' : undefined}
                onDragOver={(event) => {
                  event.preventDefault()
                  if (dragOverSlot !== slot) setDragOverSlot(slot)
                }}
                onDragLeave={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                    setDragOverSlot((current) => (current === slot ? null : current))
                  }
                }}
                onDrop={(event) => handleDrop(slot, event)}
              >
                <div className="theme-images__card-head">
                  <div className="theme-images__card-copy">
                    <h4 className="theme-images__card-title">{slotLabel}</h4>
                    <p className="theme-images__card-desc">{slotDesc}</p>
                  </div>
                </div>

                <input
                  ref={(node) => {
                    fileInputsRef.current[slot] = node
                  }}
                  type="file"
                  accept="image/png,image/webp,image/jpeg,image/gif"
                  className="theme-images__file-input"
                  data-testid={`image-upload-input-${slot}`}
                  aria-label={`${t('themeImages.actions.upload')} — ${slotLabel}`}
                  onChange={(event) => handleInputChange(slot, event)}
                />

                {!entry ? (
                  <div className="theme-images__dropzone">
                    <p className="theme-images__drop-hint">{t('themeImages.actions.dropHint')}</p>
                    <button
                      type="button"
                      className="button button--secondary"
                      data-testid={`image-upload-btn-${slot}`}
                      disabled={isUploading}
                      onClick={() => fileInputsRef.current[slot]?.click()}
                    >
                      {isUploading ? t('themeImages.actions.uploading') : t('themeImages.actions.upload')}
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="theme-images__preview-row">
                      <div className="theme-images__thumb-wrap">
                        {thumbUrl ? (
                          <img
                            src={thumbUrl}
                            alt={t('themeImages.preview.alt', { slot: slotLabel })}
                            className={`theme-images__thumb${kind !== 'background' ? ' theme-images__thumb--contain' : ''}`}
                          />
                        ) : null}
                      </div>
                      <div className="theme-images__preview-info">
                        {assetInfo && assetInfo.width && assetInfo.height ? (
                          <span className="theme-images__meta">
                            {t('themeImages.preview.meta', {
                              width: String(assetInfo.width),
                              height: String(assetInfo.height),
                              size: formatAssetBytes(assetInfo.bytes),
                            })}
                          </span>
                        ) : null}
                        <div className="theme-images__actions">
                          <button
                            type="button"
                            className="button button--secondary"
                            data-testid={`image-replace-${slot}`}
                            disabled={isUploading}
                            onClick={() => fileInputsRef.current[slot]?.click()}
                          >
                            {isUploading ? t('themeImages.actions.uploading') : t('themeImages.actions.replace')}
                          </button>
                          <button
                            type="button"
                            className="ghost-button"
                            data-testid={`image-remove-${slot}`}
                            disabled={isUploading}
                            onClick={() => handleRemove(slot)}
                          >
                            {t('themeImages.actions.remove')}
                          </button>
                        </div>
                      </div>
                    </div>

                    <div className="theme-images__controls">
                      {bgEntry && isBackgroundSlot(slot) ? (
                        <>
                          <div className="theme-images__grid">
                            <label className="theme-images__field">
                              <span className="theme-images__label">{t('themeImages.controls.fit')}</span>
                              <select
                                className="theme-images__select"
                                data-testid={`image-fit-${slot}`}
                                value={bgEntry.fit ?? 'cover'}
                                onChange={(event) => {
                                  const nextFit = event.target.value as ImageFitOption
                                  updateBackground(slot, (prev) => ({ ...prev, fit: nextFit }))
                                }}
                              >
                                {IMAGE_FIT_OPTIONS.map((opt) => (
                                  <option key={opt} value={opt}>
                                    {t(`themeImages.controls.fitOptions.${opt}`)}
                                  </option>
                                ))}
                              </select>
                            </label>

                            <label className="theme-images__field">
                              <span className="theme-images__label">{t('themeImages.controls.repeat')}</span>
                              <select
                                className="theme-images__select"
                                data-testid={`image-repeat-${slot}`}
                                value={bgEntry.repeat ?? 'no-repeat'}
                                onChange={(event) => {
                                  const nextRepeat = event.target.value as ThemeRepeat
                                  updateBackground(slot, (prev) => ({ ...prev, repeat: nextRepeat }))
                                }}
                              >
                                {IMAGE_REPEAT_OPTIONS.map((opt) => (
                                  <option key={opt} value={opt}>
                                    {t(`themeImages.controls.repeatOptions.${opt}`)}
                                  </option>
                                ))}
                              </select>
                            </label>
                          </div>

                          <div className="theme-images__grid">
                            <label className="theme-images__field">
                              <span className="theme-images__field-head">
                                <span className="theme-images__label">{t('themeImages.controls.positionX')}</span>
                                <span className="theme-images__value">{Math.round(bgEntry.position?.x ?? 50)}%</span>
                              </span>
                              <input
                                type="range"
                                min={0}
                                max={100}
                                step={1}
                                className="theme-images__range"
                                data-testid={`image-pos-x-${slot}`}
                                value={bgEntry.position?.x ?? 50}
                                onChange={(event) => {
                                  const x = Number(event.target.value)
                                  updateBackground(
                                    slot,
                                    (prev) => ({
                                      ...prev,
                                      position: { x, y: prev.position?.y ?? 50 },
                                    }),
                                    `images.${slot}.position`,
                                  )
                                }}
                              />
                            </label>

                            <label className="theme-images__field">
                              <span className="theme-images__field-head">
                                <span className="theme-images__label">{t('themeImages.controls.positionY')}</span>
                                <span className="theme-images__value">{Math.round(bgEntry.position?.y ?? 50)}%</span>
                              </span>
                              <input
                                type="range"
                                min={0}
                                max={100}
                                step={1}
                                className="theme-images__range"
                                data-testid={`image-pos-y-${slot}`}
                                value={bgEntry.position?.y ?? 50}
                                onChange={(event) => {
                                  const y = Number(event.target.value)
                                  updateBackground(
                                    slot,
                                    (prev) => ({
                                      ...prev,
                                      position: { x: prev.position?.x ?? 50, y },
                                    }),
                                    `images.${slot}.position`,
                                  )
                                }}
                              />
                            </label>
                          </div>

                          <div className="theme-images__grid">
                            <label className="theme-images__field">
                              <span className="theme-images__field-head">
                                <span className="theme-images__label">{t('themeImages.controls.opacity')}</span>
                                <span className="theme-images__value">{Math.round((bgEntry.opacity ?? 1) * 100)}%</span>
                              </span>
                              <input
                                type="range"
                                min={0}
                                max={1}
                                step={0.05}
                                className="theme-images__range"
                                data-testid={`image-opacity-${slot}`}
                                value={bgEntry.opacity ?? 1}
                                onChange={(event) => {
                                  const opacity = Number(event.target.value)
                                  updateBackground(
                                    slot,
                                    (prev) => ({ ...prev, opacity }),
                                    `images.${slot}.opacity`,
                                  )
                                }}
                              />
                            </label>

                            <label className="theme-images__field">
                              <span className="theme-images__label">{t('themeImages.controls.blur')}</span>
                              <select
                                className="theme-images__select"
                                data-testid={`image-blur-${slot}`}
                                value={String(bgEntry.blur ?? 0)}
                                onChange={(event) => {
                                  const blur = Number(event.target.value) as ThemeBlur
                                  updateBackground(slot, (prev) => ({ ...prev, blur }))
                                }}
                              >
                                {IMAGE_BLUR_OPTIONS.map((b) => (
                                  <option key={b} value={String(b)}>
                                    {b === 0
                                      ? t('themeImages.controls.blurNone')
                                      : t('themeImages.controls.blurPx', { value: String(b) })}
                                  </option>
                                ))}
                              </select>
                            </label>
                          </div>

                          <div className="theme-images__veil-box">
                            <div className="theme-images__veil-head">
                              <h5 className="theme-images__veil-title">{t('themeImages.controls.veilTitle')}</h5>
                              <button
                                type="button"
                                className="ghost-button"
                                data-testid={`image-adjust-veil-${slot}`}
                                onClick={() => handleAdjustVeil(slot)}
                              >
                                {t('themeImages.actions.adjustVeil')}
                              </button>
                            </div>

                            {veilEval ? (
                              <p
                                className={`theme-images__veil-status${!veilEval.ok ? ' theme-images__veil-status--warn' : ''}`}
                                data-testid={`image-veil-status-${slot}`}
                              >
                                {veilAutoCheck && !veilAutoCheck.achievable
                                  ? t('themeImages.veil.unachievable')
                                  : veilEval.ok
                                    ? t('themeImages.veil.ok', { ratio: veilEval.minContrast.toFixed(1) })
                                    : t('themeImages.veil.low', { ratio: veilEval.minContrast.toFixed(1) })}
                              </p>
                            ) : null}

                            <div className="theme-images__veil-color-row">
                              <label className="theme-images__field" style={{ flex: '1 1 130px' }}>
                                <span className="theme-images__label">{t('themeImages.controls.veilColor')}</span>
                                <select
                                  className="theme-images__select"
                                  data-testid={`image-veil-mode-${slot}`}
                                  value={isThemeBgVeil ? 'theme' : 'custom'}
                                  onChange={(event) => {
                                    const nextColor = event.target.value === 'theme'
                                      ? DEFAULT_VEIL_COLOR
                                      : customVeilHex
                                    updateBackground(slot, (prev) => ({
                                      ...prev,
                                      veil: {
                                        color: nextColor,
                                        strength: prev.veil?.strength ?? 0.5,
                                      },
                                    }))
                                  }}
                                >
                                  <option value="theme">{t('themeImages.controls.veilColorTheme')}</option>
                                  <option value="custom">{t('themeImages.controls.veilColorCustom')}</option>
                                </select>
                              </label>

                              {!isThemeBgVeil ? (
                                <input
                                  type="color"
                                  className="theme-images__color-input"
                                  aria-label={t('themeImages.controls.veilHexLabel')}
                                  data-testid={`image-veil-color-${slot}`}
                                  value={customVeilHex}
                                  onChange={(event) => {
                                    const hex = event.target.value
                                    if (!isValidOpaqueHex(hex)) return
                                    updateBackground(
                                      slot,
                                      (prev) => ({
                                        ...prev,
                                        veil: {
                                          color: hex,
                                          strength: prev.veil?.strength ?? 0.5,
                                        },
                                      }),
                                      `images.${slot}.veil.color`,
                                    )
                                  }}
                                />
                              ) : null}
                            </div>

                            <label className="theme-images__field">
                              <span className="theme-images__field-head">
                                <span className="theme-images__label">{t('themeImages.controls.veilStrength')}</span>
                                <span className="theme-images__value">
                                  {Math.round((bgEntry.veil?.strength ?? 0) * 100)}%
                                </span>
                              </span>
                              <input
                                type="range"
                                min={0}
                                max={1}
                                step={0.01}
                                className="theme-images__range"
                                data-testid={`image-veil-strength-${slot}`}
                                value={bgEntry.veil?.strength ?? 0}
                                onChange={(event) => {
                                  const strength = Number(event.target.value)
                                  updateBackground(
                                    slot,
                                    (prev) => ({
                                      ...prev,
                                      veil: {
                                        color: prev.veil?.color ?? DEFAULT_VEIL_COLOR,
                                        strength,
                                      },
                                    }),
                                    `images.${slot}.veil.strength`,
                                  )
                                }}
                              />
                            </label>
                          </div>
                        </>
                      ) : null}

                      {figEntry && !isBackgroundSlot(slot) ? (
                        <>
                          <label className="theme-images__field">
                            <span className="theme-images__field-head">
                              <span className="theme-images__label">{t('themeImages.controls.opacity')}</span>
                              <span className="theme-images__value">{Math.round((figEntry.opacity ?? 1) * 100)}%</span>
                            </span>
                            <input
                              type="range"
                              min={0}
                              max={1}
                              step={0.05}
                              className="theme-images__range"
                              data-testid={`image-opacity-${slot}`}
                              value={figEntry.opacity ?? 1}
                              onChange={(event) => {
                                const opacity = Number(event.target.value)
                                updateFigure(
                                  slot,
                                  (prev) => ({ ...prev, opacity }),
                                  `images.${slot}.opacity`,
                                )
                              }}
                            />
                          </label>

                          {isStickerSlot(slot) ? (
                            <label className="theme-images__field">
                              <span className="theme-images__field-head">
                                <span className="theme-images__label">{t('themeImages.controls.maxSize')}</span>
                                <span className="theme-images__value">
                                  {t('themeImages.controls.blurPx', {
                                    value: String(Math.round(figEntry.maxSize ?? STICKER_DEFAULT_SIZE)),
                                  })}
                                </span>
                              </span>
                              <input
                                type="range"
                                min={STICKER_MIN_SIZE}
                                max={STICKER_MAX_SIZE}
                                step={4}
                                className="theme-images__range"
                                data-testid={`image-maxsize-${slot}`}
                                value={figEntry.maxSize ?? STICKER_DEFAULT_SIZE}
                                onChange={(event) => {
                                  const maxSize = Math.round(Number(event.target.value))
                                  updateFigure(
                                    slot,
                                    (prev) => ({ ...prev, maxSize }),
                                    `images.${slot}.maxSize`,
                                  )
                                }}
                              />
                            </label>
                          ) : null}
                          {isStickerSlot(slot) ? (
                            <StickerMotionControls
                              slot={slot}
                              motion={figEntry.motion}
                              onChange={(motion, group) => updateFigure(
                                slot,
                                (prev) => {
                                  const next = { ...prev }
                                  if (motion) next.motion = motion
                                  else delete next.motion
                                  return next
                                },
                                group,
                              )}
                            />
                          ) : null}
                        </>
                      ) : null}
                    </div>
                  </>
                )}

                {errorCode ? (
                  <p className="theme-images__error" role="alert">
                    {t(`themeImages.errors.${errorCode}`)}
                  </p>
                ) : null}
              </article>
            )
          })}
        </section>
      ))}
    </div>
  )
}
