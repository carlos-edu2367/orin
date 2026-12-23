import { useI18n } from '../../../i18n'
import type { ThemeDocument, ThemeLayout } from '../engine/types'
import type { ThemeDraftStore } from './contract'

export interface ThemeLayoutTabProps {
  store: ThemeDraftStore
  theme: ThemeDocument
  useThemeLayoutEnabled: boolean
}

function pruneLayout(layout: ThemeLayout): ThemeLayout | undefined {
  const next: ThemeLayout = {}
  if (layout.sidebar) {
    const sb: NonNullable<ThemeLayout['sidebar']> = {}
    if (layout.sidebar.side) sb.side = layout.sidebar.side
    if (layout.sidebar.style) sb.style = layout.sidebar.style
    if (layout.sidebar.initial) sb.initial = layout.sidebar.initial
    if (Object.keys(sb).length > 0) next.sidebar = sb
  }
  if (layout.header) next.header = layout.header
  if (layout.density) next.density = layout.density
  if (layout.composer) {
    const comp: NonNullable<ThemeLayout['composer']> = {}
    if (layout.composer.style) comp.style = layout.composer.style
    if (layout.composer.width) comp.width = layout.composer.width
    if (Object.keys(comp).length > 0) next.composer = comp
  }
  if (layout.codePanel) next.codePanel = layout.codePanel
  return Object.keys(next).length > 0 ? next : undefined
}

export function ThemeLayoutTab({
  store,
  theme,
  useThemeLayoutEnabled,
}: ThemeLayoutTabProps) {
  const { t } = useI18n()
  const layout = theme.layout ?? {}

  function patchLayout(updater: (cur: ThemeLayout) => ThemeLayout) {
    store.update((doc) => {
      const updated = pruneLayout(updater({ ...(doc.layout ?? {}) }))
      const next = { ...doc }
      if (updated) {
        next.layout = updated
      } else {
        delete next.layout
      }
      return next
    })
  }

  const sidebarSide = layout.sidebar?.side ?? 'left'
  const sidebarStyle = layout.sidebar?.style ?? 'docked'
  const sidebarInitial = layout.sidebar?.initial ?? 'open'
  const headerMode = layout.header ?? 'normal'
  const density = layout.density ?? 'normal'
  const composerStyle = layout.composer?.style ?? 'docked'
  const composerWidth = layout.composer?.width ?? ''
  const codePanel = layout.codePanel ?? 'right'

  return (
    <div className="theme-editor__section-stack" data-testid="theme-editor-layout-tab">
      {!useThemeLayoutEnabled && (
        <p className="theme-editor__notice" role="status" data-testid="theme-editor-layout-disabled-notice">
          {t('themeEditor.layout.disabledNotice')}
        </p>
      )}

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.layout.sidebarTitle')}</h4>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.layout.sidebarSide')}</span>
          <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.sidebarSide')}>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarSide === 'left' ? ' is-active' : ''}`}
              aria-pressed={sidebarSide === 'left'}
              data-testid="theme-editor-layout-sidebar-left"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), side: 'left' } }))
              }
            >
              {t('themeEditor.layout.sidebarLeft')}
            </button>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarSide === 'right' ? ' is-active' : ''}`}
              aria-pressed={sidebarSide === 'right'}
              data-testid="theme-editor-layout-sidebar-right"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), side: 'right' } }))
              }
            >
              {t('themeEditor.layout.sidebarRight')}
            </button>
          </div>
        </div>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.layout.sidebarStyle')}</span>
          <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.sidebarStyle')}>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarStyle === 'docked' ? ' is-active' : ''}`}
              aria-pressed={sidebarStyle === 'docked'}
              data-testid="theme-editor-layout-sidebar-docked"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), style: 'docked' } }))
              }
            >
              {t('themeEditor.layout.sidebarDocked')}
            </button>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarStyle === 'floating' ? ' is-active' : ''}`}
              aria-pressed={sidebarStyle === 'floating'}
              data-testid="theme-editor-layout-sidebar-floating"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), style: 'floating' } }))
              }
            >
              {t('themeEditor.layout.sidebarFloating')}
            </button>
          </div>
        </div>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.layout.sidebarInitial')}</span>
          <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.sidebarInitial')}>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarInitial === 'open' ? ' is-active' : ''}`}
              aria-pressed={sidebarInitial === 'open'}
              data-testid="theme-editor-layout-sidebar-open"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), initial: 'open' } }))
              }
            >
              {t('themeEditor.layout.sidebarOpen')}
            </button>
            <button
              type="button"
              className={`unified-hub__segmented-btn${sidebarInitial === 'collapsed' ? ' is-active' : ''}`}
              aria-pressed={sidebarInitial === 'collapsed'}
              data-testid="theme-editor-layout-sidebar-collapsed"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, sidebar: { ...(cur.sidebar ?? {}), initial: 'collapsed' } }))
              }
            >
              {t('themeEditor.layout.sidebarCollapsed')}
            </button>
          </div>
        </div>
      </div>

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.layout.headerTitle')}</h4>
        <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.headerTitle')}>
          <button
            type="button"
            className={`unified-hub__segmented-btn${headerMode === 'normal' ? ' is-active' : ''}`}
            aria-pressed={headerMode === 'normal'}
            data-testid="theme-editor-layout-header-normal"
            onClick={() => patchLayout((cur) => ({ ...cur, header: 'normal' }))}
          >
            {t('themeEditor.layout.headerNormal')}
          </button>
          <button
            type="button"
            className={`unified-hub__segmented-btn${headerMode === 'compact' ? ' is-active' : ''}`}
            aria-pressed={headerMode === 'compact'}
            data-testid="theme-editor-layout-header-compact"
            onClick={() => patchLayout((cur) => ({ ...cur, header: 'compact' }))}
          >
            {t('themeEditor.layout.headerCompact')}
          </button>
        </div>

        <h4 className="theme-editor__group-title">{t('themeEditor.layout.densityTitle')}</h4>
        <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.densityTitle')}>
          {(['compact', 'normal', 'comfortable'] as const).map((d) => (
            <button
              key={d}
              type="button"
              className={`unified-hub__segmented-btn${density === d ? ' is-active' : ''}`}
              aria-pressed={density === d}
              data-testid={`theme-editor-layout-density-${d}`}
              onClick={() => patchLayout((cur) => ({ ...cur, density: d }))}
            >
              {d === 'compact'
                ? t('themeEditor.layout.densityCompact')
                : d === 'normal'
                  ? t('themeEditor.layout.densityNormal')
                  : t('themeEditor.layout.densityComfortable')}
            </button>
          ))}
        </div>
      </div>

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.layout.composerTitle')}</h4>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.layout.composerStyle')}</span>
          <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.composerStyle')}>
            <button
              type="button"
              className={`unified-hub__segmented-btn${composerStyle === 'docked' ? ' is-active' : ''}`}
              aria-pressed={composerStyle === 'docked'}
              data-testid="theme-editor-layout-composer-docked"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, composer: { ...(cur.composer ?? {}), style: 'docked' } }))
              }
            >
              {t('themeEditor.layout.composerDocked')}
            </button>
            <button
              type="button"
              className={`unified-hub__segmented-btn${composerStyle === 'floating' ? ' is-active' : ''}`}
              aria-pressed={composerStyle === 'floating'}
              data-testid="theme-editor-layout-composer-floating"
              onClick={() =>
                patchLayout((cur) => ({ ...cur, composer: { ...(cur.composer ?? {}), style: 'floating' } }))
              }
            >
              {t('themeEditor.layout.composerFloating')}
            </button>
          </div>
        </div>

        <div className="theme-editor__field-col">
          <span className="theme-editor__field-label">{t('themeEditor.layout.composerWidth')}</span>
          <div className="theme-editor__pill-grid" role="group" aria-label={t('themeEditor.layout.composerWidth')}>
            {(
              [
                { val: '', label: t('themeEditor.layout.composerWidthDefault') },
                { val: 'narrow', label: t('themeEditor.layout.composerWidthNarrow') },
                { val: 'wide', label: t('themeEditor.layout.composerWidthWide') },
                { val: 'full', label: t('themeEditor.layout.composerWidthFull') },
              ] as const
            ).map((opt) => (
              <button
                key={opt.val || 'default'}
                type="button"
                className={`unified-hub__segmented-btn${composerWidth === opt.val ? ' is-active' : ''}`}
                aria-pressed={composerWidth === opt.val}
                data-testid={`theme-editor-layout-composer-width-${opt.val || 'default'}`}
                onClick={() =>
                  patchLayout((cur) => {
                    const nextComp = { ...(cur.composer ?? {}) }
                    if (opt.val === '') {
                      delete nextComp.width
                    } else {
                      nextComp.width = opt.val
                    }
                    return { ...cur, composer: nextComp }
                  })
                }
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.layout.codePanelTitle')}</h4>
        <div className="theme-editor__segmented" role="group" aria-label={t('themeEditor.layout.codePanelTitle')}>
          <button
            type="button"
            className={`unified-hub__segmented-btn${codePanel === 'right' ? ' is-active' : ''}`}
            aria-pressed={codePanel === 'right'}
            data-testid="theme-editor-layout-code-right"
            onClick={() => patchLayout((cur) => ({ ...cur, codePanel: 'right' }))}
          >
            {t('themeEditor.layout.codePanelRight')}
          </button>
          <button
            type="button"
            className={`unified-hub__segmented-btn${codePanel === 'left' ? ' is-active' : ''}`}
            aria-pressed={codePanel === 'left'}
            data-testid="theme-editor-layout-code-left"
            onClick={() => patchLayout((cur) => ({ ...cur, codePanel: 'left' }))}
          >
            {t('themeEditor.layout.codePanelLeft')}
          </button>
        </div>
      </div>
    </div>
  )
}
