import type { CSSProperties } from 'react'
import type { ThemePreviewMap } from '../../../api/themes'
import type { ThemePalette } from '../engine/types'

type SwatchStyle = CSSProperties & {
  '--tg-bg': string
  '--tg-surface': string
  '--tg-text': string
  '--tg-accent': string
}

function buildSwatchStyle(palette: ThemePalette): SwatchStyle {
  return {
    '--tg-bg': palette.background,
    '--tg-surface': palette.surface,
    '--tg-text': palette.text,
    '--tg-accent': palette.accent,
  }
}

function VariantMiniature({ palette, half }: { palette: ThemePalette; half?: 'dark' | 'light' }) {
  return (
    <span
      className={`theme-gallery__thumb-pane${half ? ` is-${half}` : ''}`}
      style={buildSwatchStyle(palette)}
    >
      <span className="theme-gallery__thumb-rail">
        <span className="theme-gallery__thumb-dot" />
        <span className="theme-gallery__thumb-line is-short" />
        <span className="theme-gallery__thumb-line" />
      </span>
      <span className="theme-gallery__thumb-canvas">
        <span className="theme-gallery__thumb-card">
          <span className="theme-gallery__thumb-line is-title" />
          <span className="theme-gallery__thumb-line is-muted" />
        </span>
        <span className="theme-gallery__thumb-pill" />
      </span>
    </span>
  )
}

export function ThemeThumbnail({
  preview,
  damaged = false,
}: {
  preview: ThemePreviewMap
  damaged?: boolean
}) {
  const dark = preview.dark
  const light = preview.light

  if (damaged || (!dark && !light)) {
    return (
      <div className="theme-gallery__thumb is-placeholder" aria-hidden="true" data-testid="theme-thumb-placeholder">
        <span className="theme-gallery__thumb-placeholder-bars" />
      </div>
    )
  }

  if (dark && light) {
    return (
      <div className="theme-gallery__thumb is-dual" aria-hidden="true" data-testid="theme-thumb-dual">
        <VariantMiniature palette={dark} half="dark" />
        <VariantMiniature palette={light} half="light" />
      </div>
    )
  }

  const single = dark ?? light!
  return (
    <div className="theme-gallery__thumb is-single" aria-hidden="true" data-testid="theme-thumb-single">
      <VariantMiniature palette={single} />
    </div>
  )
}
