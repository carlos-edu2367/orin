import { useRef, useState, type ChangeEvent } from 'react'
import { useI18n, type TranslationKey } from '../../../i18n'
import type { ThemeAssets, ThemeDocument, ThemeFont, ThemeFontFace, ThemeFontStack } from '../engine/types'
import type { ThemeDraftStore } from './contract'
import { THEME_FONT_STACKS, countFontFaces } from './editorHelpers'
import { ThemeNumericInput } from './ThemeNumericInput'

export interface ThemeFontsTabProps {
  store: ThemeDraftStore
  theme: ThemeDocument
  assets: ThemeAssets
}

const MAX_FONT_FACES = 4

const STACK_LABEL_KEYS: Record<ThemeFontStack, TranslationKey> = {
  orin: 'themeEditor.fonts.stacks.orin',
  system: 'themeEditor.fonts.stacks.system',
  rounded: 'themeEditor.fonts.stacks.rounded',
  serif: 'themeEditor.fonts.stacks.serif',
  mono: 'themeEditor.fonts.stacks.mono',
  pixel: 'themeEditor.fonts.stacks.pixel',
  handwritten: 'themeEditor.fonts.stacks.handwritten',
}

function FontRoleCard({
  role,
  title,
  font,
  assets,
  totalFaces,
  store,
}: {
  role: 'ui' | 'code'
  title: string
  font: ThemeFont | undefined
  assets: ThemeAssets
  totalFaces: number
  store: ThemeDraftStore
}) {
  const { t } = useI18n()
  const fileRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)

  const currentStack: ThemeFontStack = font?.stack ?? (role === 'code' ? 'mono' : 'orin')
  const faces = font?.faces ?? []
  const atLimit = totalFaces >= MAX_FONT_FACES

  function updateRoleFont(updater: (current: ThemeFont) => ThemeFont) {
    store.update((doc) => {
      const base: ThemeFont = doc.typography?.[role] ?? { stack: currentStack }
      const nextFont = updater({
        stack: base.stack,
        ...(base.faces && base.faces.length > 0 ? { faces: [...base.faces] } : {}),
      })
      if (nextFont.faces && nextFont.faces.length === 0) {
        delete nextFont.faces
      }
      return {
        ...doc,
        typography: {
          ...(doc.typography ?? {}),
          [role]: nextFont,
        },
      }
    })
  }

  async function handleFileSelect(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setUploadError(null)
    setUploading(true)
    try {
      const { sha256 } = await store.uploadAsset(file)
      const newFace: ThemeFontFace = {
        asset: `asset:${sha256}`,
        weight: [400, 700],
        style: 'normal',
      }
      updateRoleFont((cur) => ({
        ...cur,
        faces: [...(cur.faces ?? []), newFace],
      }))
    } catch {
      setUploadError(t('themeEditor.fonts.uploadError'))
    } finally {
      setUploading(false)
    }
  }

  function updateFace(idx: number, updater: (f: ThemeFontFace) => ThemeFontFace) {
    updateRoleFont((cur) => ({
      ...cur,
      faces: (cur.faces ?? []).map((face, i) => (i === idx ? updater(face) : face)),
    }))
  }

  function removeFace(idx: number) {
    updateRoleFont((cur) => ({
      ...cur,
      faces: (cur.faces ?? []).filter((_, i) => i !== idx),
    }))
  }

  return (
    <div className="theme-editor__card" data-testid={`theme-editor-font-${role}`}>
      <h4 className="theme-editor__group-title">{title}</h4>

      <div className="theme-editor__field-col">
        <label className="theme-editor__field-label" htmlFor={`theme-font-stack-${role}`}>
          {t('themeEditor.fonts.stackLabel')}
        </label>
        <select
          id={`theme-font-stack-${role}`}
          className="unified-hub__select theme-editor__select"
          value={currentStack}
          data-testid={`theme-editor-font-stack-${role}`}
          onChange={(e) =>
            updateRoleFont((cur) => ({
              ...cur,
              stack: e.target.value as ThemeFontStack,
            }))
          }
        >
          {THEME_FONT_STACKS.map((stack) => (
            <option key={stack} value={stack}>
              {t(STACK_LABEL_KEYS[stack])}
            </option>
          ))}
        </select>
      </div>

      <div className="theme-editor__sub-stack">
        <div className="theme-editor__row-between">
          <span className="theme-editor__field-label">{t('themeEditor.fonts.customFacesTitle')}</span>
          <button
            type="button"
            className="button button--quiet theme-editor__compact-btn"
            disabled={atLimit || uploading}
            data-testid={`theme-editor-font-upload-${role}`}
            onClick={() => fileRef.current?.click()}
          >
            {uploading ? t('themeEditor.fonts.uploading') : t('themeEditor.fonts.uploadWoff2')}
          </button>
        </div>

        <input
          ref={fileRef}
          type="file"
          accept=".woff2,font/woff2"
          className="theme-editor__sr-only"
          onChange={(e) => void handleFileSelect(e)}
        />

        {atLimit && <p className="theme-editor__hint">{t('themeEditor.fonts.limitReached')}</p>}
        {uploadError && (
          <p className="theme-editor__error-inline" role="alert">
            {uploadError}
          </p>
        )}

        {faces.map((face, idx) => {
          const sha = face.asset.startsWith('asset:') ? face.asset.slice('asset:'.length) : face.asset
          const info = assets[sha]
          const displayName = info?.name ?? face.asset
          const [minW, maxW] = face.weight ?? [400, 700]

          return (
            <div key={`${face.asset}-${idx}`} className="theme-editor__subcard">
              <div className="theme-editor__row-between">
                <span className="theme-editor__token-name" title={displayName}>
                  {displayName}
                </span>
                <button
                  type="button"
                  className="onboarding-link-btn theme-editor__mini-link"
                  onClick={() => removeFace(idx)}
                >
                  {t('themeEditor.actions.remove')}
                </button>
              </div>

              <div className="theme-editor__grid-3">
                <label className="theme-editor__mini-field">
                  <span>{t('themeEditor.fonts.weightMin')}</span>
                  <ThemeNumericInput
                    min={100}
                    max={900}
                    step={100}
                    integer
                    value={minW}
                    fallback={400}
                    onCommit={(next) => {
                      const nextMin = next ?? 400
                      updateFace(idx, (f) => ({
                        ...f,
                        weight: [nextMin, Math.max(nextMin, maxW)],
                      }))
                    }}
                  />
                </label>

                <label className="theme-editor__mini-field">
                  <span>{t('themeEditor.fonts.weightMax')}</span>
                  <ThemeNumericInput
                    min={100}
                    max={900}
                    step={100}
                    integer
                    value={maxW}
                    fallback={700}
                    onCommit={(next) => {
                      const nextMax = next ?? 700
                      updateFace(idx, (f) => ({
                        ...f,
                        weight: [Math.min(minW, nextMax), nextMax],
                      }))
                    }}
                  />
                </label>

                <label className="theme-editor__mini-field">
                  <span>{t('themeEditor.fonts.styleLabel')}</span>
                  <select
                    className="unified-hub__select theme-editor__select"
                    value={face.style ?? 'normal'}
                    onChange={(e) =>
                      updateFace(idx, (f) => ({
                        ...f,
                        style: e.target.value as 'normal' | 'italic',
                      }))
                    }
                  >
                    <option value="normal">{t('themeEditor.fonts.styleNormal')}</option>
                    <option value="italic">{t('themeEditor.fonts.styleItalic')}</option>
                  </select>
                </label>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function ThemeFontsTab({ store, theme, assets }: ThemeFontsTabProps) {
  const { t } = useI18n()
  const totalFaces = countFontFaces(theme)

  return (
    <div className="theme-editor__section-stack" data-testid="theme-editor-fonts-tab">
      <FontRoleCard
        role="ui"
        title={t('themeEditor.fonts.uiTitle')}
        font={theme.typography?.ui}
        assets={assets}
        totalFaces={totalFaces}
        store={store}
      />
      <FontRoleCard
        role="code"
        title={t('themeEditor.fonts.codeTitle')}
        font={theme.typography?.code}
        assets={assets}
        totalFaces={totalFaces}
        store={store}
      />
    </div>
  )
}
