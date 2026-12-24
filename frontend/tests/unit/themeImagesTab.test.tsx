import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../src/api/errors'
import type { ThemeDraftSnapshot, ThemeDraftStore } from '../../src/features/themes/editor/contract'
import type { ThemeAssetInfo, ThemeDocument } from '../../src/features/themes/engine/types'
import { ThemeImagesTab } from '../../src/features/themes/images/ThemeImagesTab'
import { I18nProvider } from '../../src/i18n'
import { validateImageFile } from '../../src/features/themes/images/slots'

const SHA_LIGHT = 'a'.repeat(64)
const SHA_DARK = 'b'.repeat(64)
const SHA_STICKER = 'c'.repeat(64)

function makeTheme(overrides?: Partial<ThemeDocument>): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'Teste Imagens',
    variants: {
      dark: {
        palette: {
          background: '#101014',
          surface: '#1c1b24',
          text: '#f4f3f8',
          accent: '#a78bfa',
        },
      },
      light: {
        palette: {
          background: '#f6f4ef',
          surface: '#ffffff',
          text: '#181622',
          accent: '#6d28d9',
        },
      },
    },
    ...overrides,
  }
}

function makeHarness(initialTheme: ThemeDocument, initialAssets: Record<string, ThemeAssetInfo> = {}) {
  let snapshot: ThemeDraftSnapshot = {
    themeId: 'thm_img_1',
    status: 'ready',
    theme: initialTheme,
    css: '',
    assets: initialAssets,
    dirty: false,
    canUndo: false,
    canRedo: false,
    errorCode: null,
  }
  const listeners = new Set<() => void>()
  const uploadAsset = vi.fn(async (_file: File) => {
    const info: ThemeAssetInfo = {
      name: `${SHA_LIGHT}.webp`,
      kind: 'image',
      bytes: 12000,
      width: 1920,
      height: 1080,
      luma: { p5: 0.85, p95: 0.98 },
    }
    snapshot = {
      ...snapshot,
      assets: { ...snapshot.assets, [SHA_LIGHT]: info },
    }
    listeners.forEach((fn) => fn())
    return { sha256: SHA_LIGHT, info }
  })

  const update = vi.fn((change: (theme: ThemeDocument) => ThemeDocument, _opts?: { group?: string }) => {
    if (!snapshot.theme) return
    snapshot = {
      ...snapshot,
      theme: change(snapshot.theme),
      dirty: true,
    }
    listeners.forEach((fn) => fn())
  })

  const store: ThemeDraftStore = {
    subscribe: (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    getSnapshot: () => snapshot,
    update,
    updateCss: vi.fn(),
    undo: vi.fn(),
    redo: vi.fn(),
    uploadAsset,
    flush: vi.fn(async () => {}),
    publish: vi.fn(async () => {}),
    discard: vi.fn(async () => {}),
    dispose: vi.fn(),
  }

  return {
    store,
    getSnapshot: () => snapshot,
    uploadAsset,
    update,
  }
}

describe('ThemeImagesTab', () => {
  it('renders all 9 theme image slots and expands focusSlot when provided', () => {
    const harness = makeHarness(makeTheme())
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab
          store={harness.store}
          snapshot={harness.getSnapshot()}
          variant="dark"
          focusSlot="sticker-bottom-right"
        />
      </I18nProvider>,
    )

    const expectedSlots = [
      'app-background',
      'chat-background',
      'sidebar-background',
      'home-hero',
      'mascot',
      'assistant-avatar',
      'sticker-top-right',
      'sticker-bottom-right',
      'empty-state',
    ]
    for (const slot of expectedSlots) {
      expect(screen.getByTestId(`image-slot-${slot}`)).toBeInTheDocument()
    }
    expect(screen.getByTestId('image-slot-sticker-bottom-right')).toHaveAttribute('data-focused', 'true')
  })

  it('uploads via file input, calls uploadAsset then update, and auto-applies minimum veil for background slots', async () => {
    const harness = makeHarness(makeTheme())
    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab store={harness.store} snapshot={harness.getSnapshot()} variant="dark" />
      </I18nProvider>,
    )

    const card = screen.getByTestId('image-slot-app-background')
    const input = within(card).getByTestId('image-upload-input-app-background') as HTMLInputElement
    const file = new File([new Uint8Array([137, 80, 78, 71])], 'bg.png', { type: 'image/png' })

    fireEvent.change(input, { target: { files: [file] } })

    await waitFor(() => {
      expect(harness.uploadAsset).toHaveBeenCalledWith(file)
      expect(harness.update).toHaveBeenCalledTimes(1)
    })

    const nextTheme = harness.getSnapshot().theme!
    expect(nextTheme.images?.['app-background']?.image).toBe(`asset:${SHA_LIGHT}`)
    expect(nextTheme.images?.['app-background']?.veil?.color).toBe('token:--orin-page-bg')
    expect(nextTheme.images?.['app-background']?.veil?.strength).toBeGreaterThan(0.5)

    rerender(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab store={harness.store} snapshot={harness.getSnapshot()} variant="dark" />
      </I18nProvider>,
    )

    const preview = within(screen.getByTestId('image-slot-app-background')).getByRole('img')
    expect(preview).toHaveAttribute('src', `/v1/themes/thm_img_1/assets/${SHA_LIGHT}.webp`)
  })

  it('supports drag-and-drop upload, control edits (fit/position/repeat/opacity/blur/veil/maxSize), adjust veil, and remove', async () => {
    const initialTheme = makeTheme({
      images: {
        'chat-background': {
          image: `asset:${SHA_DARK}`,
          fit: 'cover',
          position: { x: 50, y: 50 },
          repeat: 'no-repeat',
          opacity: 1,
          blur: 0,
          veil: { color: 'token:--orin-page-bg', strength: 0.1 },
        },
        'sticker-top-right': {
          image: `asset:${SHA_STICKER}`,
          opacity: 0.9,
          maxSize: 160,
        },
      },
    })
    const assets: Record<string, ThemeAssetInfo> = {
      [SHA_DARK]: {
        name: `${SHA_DARK}.webp`,
        kind: 'image',
        bytes: 8000,
        width: 1200,
        height: 800,
        luma: { p5: 0.85, p95: 0.98 },
      },
      [SHA_STICKER]: {
        name: `${SHA_STICKER}.png`,
        kind: 'image',
        bytes: 4000,
        width: 240,
        height: 240,
        luma: { p5: 0.3, p95: 0.7 },
      },
    }
    const harness = makeHarness(initialTheme, assets)

    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab store={harness.store} snapshot={harness.getSnapshot()} variant="dark" />
      </I18nProvider>,
    )

    // Drag and drop on mascot slot
    const mascotCard = screen.getByTestId('image-slot-mascot')
    const dropFile = new File([new Uint8Array([1, 2, 3, 4])], 'mascot.webp', { type: 'image/webp' })
    fireEvent.dragOver(mascotCard, { dataTransfer: { files: [dropFile] } })
    expect(mascotCard).toHaveAttribute('data-drag-over', 'true')
    fireEvent.drop(mascotCard, { dataTransfer: { files: [dropFile] } })

    await waitFor(() => {
      expect(harness.uploadAsset).toHaveBeenCalledWith(dropFile)
    })

    // Background controls on chat-background
    const chatCard = screen.getByTestId('image-slot-chat-background')
    fireEvent.change(within(chatCard).getByTestId('image-fit-chat-background'), { target: { value: 'contain' } })
    fireEvent.change(within(chatCard).getByTestId('image-repeat-chat-background'), { target: { value: 'repeat' } })
    fireEvent.change(within(chatCard).getByTestId('image-blur-chat-background'), { target: { value: '16' } })
    fireEvent.change(within(chatCard).getByTestId('image-pos-x-chat-background'), { target: { value: '25' } })
    fireEvent.change(within(chatCard).getByTestId('image-pos-y-chat-background'), { target: { value: '75' } })
    fireEvent.change(within(chatCard).getByTestId('image-opacity-chat-background'), { target: { value: '0.8' } })

    expect(harness.getSnapshot().theme?.images?.['chat-background']).toMatchObject({
      fit: 'contain',
      repeat: 'repeat',
      blur: 16,
      position: { x: 25, y: 75 },
      opacity: 0.8,
    })

    // Adjust veil button lifts low 0.1 veil to >= 4.5:1
    fireEvent.click(within(chatCard).getByTestId('image-adjust-veil-chat-background'))
    expect(harness.getSnapshot().theme?.images?.['chat-background']?.veil?.strength).toBeGreaterThan(0.5)

    // Sticker maxSize control
    const stickerCard = screen.getByTestId('image-slot-sticker-top-right')
    fireEvent.change(within(stickerCard).getByTestId('image-maxsize-sticker-top-right'), { target: { value: '240' } })
    expect(harness.getSnapshot().theme?.images?.['sticker-top-right']?.maxSize).toBe(240)

    // Remove image from chat-background
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab store={harness.store} snapshot={harness.getSnapshot()} variant="dark" />
      </I18nProvider>,
    )
    fireEvent.click(within(screen.getByTestId('image-slot-chat-background')).getByTestId('image-remove-chat-background'))
    expect(harness.getSnapshot().theme?.images?.['chat-background']).toBeUndefined()
  })

  it('shows clear errors for oversized file, SVG/unsupported format, and server asset limit', async () => {
    const harness = makeHarness(makeTheme())
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeImagesTab store={harness.store} snapshot={harness.getSnapshot()} variant="dark" />
      </I18nProvider>,
    )

    const card = screen.getByTestId('image-slot-app-background')
    const input = within(card).getByTestId('image-upload-input-app-background') as HTMLInputElement

    // 1. SVG rejected client-side without calling uploadAsset
    const svgFile = new File(['<svg></svg>'], 'icon.svg', { type: 'image/svg+xml' })
    fireEvent.change(input, { target: { files: [svgFile] } })
    await waitFor(() => {
      expect(within(card).getByRole('alert')).toHaveTextContent(/svg/i)
    })
    expect(harness.uploadAsset).not.toHaveBeenCalled()

    // 2. Oversized (> 10 MB) rejected client-side
    const bigFile = new File([new Uint8Array(10)], 'huge.png', { type: 'image/png' })
    Object.defineProperty(bigFile, 'size', { value: 11 * 1024 * 1024 })
    fireEvent.change(input, { target: { files: [bigFile] } })
    await waitFor(() => {
      expect(within(card).getByRole('alert')).toHaveTextContent(/10\s*MB/i)
    })
    expect(harness.uploadAsset).not.toHaveBeenCalled()

    // 3. Server limit error surfaced clearly
    harness.uploadAsset.mockRejectedValueOnce(
      new ApiError({ status: 422, code: 'theme_limit_exceeded', serverMessage: 'Maximum of 48 assets reached' }),
    )
    const okFile = new File([new Uint8Array([1, 2, 3])], 'ok.png', { type: 'image/png' })
    fireEvent.change(input, { target: { files: [okFile] } })
    await waitFor(() => {
      expect(within(card).getByRole('alert')).toHaveTextContent(/limite|48|36/i)
    })
  })
})

describe('animated uploads', () => {
  it('accepts GIF and WebP and still refuses APNG', () => {
    const file = (name: string, type: string) => new File(['x'], name, { type })
    expect(validateImageFile(file('a.gif', 'image/gif'))).toBeNull()
    expect(validateImageFile(file('a.webp', 'image/webp'))).toBeNull()
    expect(validateImageFile(file('a.apng', 'image/apng'))).toBe('animatedUnsupported')
  })
})
