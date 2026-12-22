import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import {
  THEME_CLIENT_HEADER_NAME,
  THEME_CLIENT_HEADER_VALUE,
  approveThemeCss,
  checkThemeCss,
  createTheme,
  deleteTheme,
  deleteThemeDraft,
  duplicateTheme,
  duplicateThemePreset,
  exportTheme,
  getActiveThemes,
  getTheme,
  getThemeCss,
  getThemeDraft,
  getThemePreset,
  importTheme,
  listThemePresets,
  listThemes,
  publishThemeDraft,
  themeAssetUrl,
  themePresetAssetUrl,
  updateActiveThemes,
  updateTheme,
  updateThemeDraft,
  uploadThemeAsset,
} from '../../src/api/themes'
import type { ThemeDocument } from '../../src/features/themes/engine'

const SAMPLE_DOC: ThemeDocument = {
  schemaVersion: 1,
  name: 'Neon Teste',
  variants: {
    dark: {
      palette: {
        background: '#101014',
        surface: '#16161d',
        text: '#f4f3f8',
        accent: '#b4a4ef',
      },
    },
  },
}

const SAMPLE_SUMMARY = {
  id: 'thm_1',
  ref: 'custom:thm_1',
  name: 'Neon Teste',
  author: 'Carlos',
  description: 'Tema de teste',
  variants: ['dark'],
  preview: {
    dark: { background: '#101014', surface: '#16161d', text: '#f4f3f8', accent: '#b4a4ef' },
  },
  etag: 'etag_abc',
  updated_at: '2026-12-22T12:00:00Z',
  has_draft: false,
  css: 'none',
}

const SAMPLE_DETAIL = {
  ...SAMPLE_SUMMARY,
  theme: SAMPLE_DOC,
  assets: {},
  css_sha256: null,
  draft: null,
}

function jsonResponse(body: unknown, status = 200, extraHeaders: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...extraHeaders },
  })
}

function headerValue(init: Parameters<typeof fetch>[1], name: string): string | null {
  return new Headers(init?.headers).get(name)
}

describe('api/themes (Seção 12.2)', () => {
  it('lista temas e presets, busca detalhes e constrói URLs de assets', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes')) {
        return jsonResponse({ themes: [SAMPLE_SUMMARY], presets: [], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/thm_1')) {
        return jsonResponse(SAMPLE_DETAIL)
      }
      if (url.endsWith('/v1/theme-presets')) {
        return jsonResponse({ presets: [{ ...SAMPLE_SUMMARY, id: 'manga', ref: 'preset:manga' }] })
      }
      if (url.endsWith('/v1/theme-presets/manga')) {
        return jsonResponse({ ...SAMPLE_DETAIL, id: 'manga', ref: 'preset:manga' })
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const listed = await listThemes(client)
    expect(listed.themes).toHaveLength(1)
    expect(listed.limits.themes).toBe(100)

    const detail = await getTheme(client, 'thm_1')
    expect(detail.id).toBe('thm_1')
    expect(detail.theme.name).toBe('Neon Teste')

    const presets = await listThemePresets(client)
    expect(presets).toHaveLength(1)
    expect(presets[0].ref).toBe('preset:manga')

    const presetDetail = await getThemePreset(client, 'manga')
    expect(presetDetail.ref).toBe('preset:manga')

    expect(themeAssetUrl(client, 'thm_1', 'abc123.webp')).toBe('/v1/themes/thm_1/assets/abc123.webp')
    expect(themePresetAssetUrl(client, 'manga', 'abc123.webp')).toBe('/v1/theme-presets/manga/assets/abc123.webp')
  })

  it('envia X-Orin-Theme-Client: 1 em toda mutação e If-Match nos PUT e publish', async () => {
    const calls: Array<{ url: string; method: string; clientHeader: string | null; ifMatch: string | null }> = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      calls.push({
        url,
        method,
        clientHeader: headerValue(init, THEME_CLIENT_HEADER_NAME),
        ifMatch: headerValue(init, 'If-Match'),
      })
      if (url.endsWith('/v1/themes') && method === 'POST') return jsonResponse(SAMPLE_DETAIL, 201)
      if (url.endsWith('/v1/themes/thm_1') && method === 'PUT') return jsonResponse(SAMPLE_DETAIL)
      if (url.endsWith('/v1/themes/thm_1') && method === 'DELETE') return jsonResponse(null, 204)
      if (url.endsWith('/v1/themes/thm_1/duplicate') && method === 'POST') return jsonResponse({ ...SAMPLE_DETAIL, id: 'thm_2', ref: 'custom:thm_2' }, 201)
      if (url.endsWith('/v1/theme-presets/manga/duplicate') && method === 'POST') return jsonResponse({ ...SAMPLE_DETAIL, id: 'thm_3', ref: 'custom:thm_3' }, 201)
      if (url.endsWith('/v1/themes/thm_1/draft') && method === 'GET') {
        return jsonResponse({ theme: SAMPLE_DOC, css: '', etag: 'draft_1', origin: 'user', base_etag: 'etag_abc', assets: {} })
      }
      if (url.endsWith('/v1/themes/thm_1/draft') && method === 'PUT') {
        return jsonResponse({ theme: SAMPLE_DOC, css: '', etag: 'draft_2', origin: 'user', base_etag: 'etag_abc', assets: {} })
      }
      if (url.endsWith('/v1/themes/thm_1/draft') && method === 'DELETE') return jsonResponse(null, 204)
      if (url.endsWith('/v1/themes/thm_1/draft/publish') && method === 'POST') return jsonResponse(SAMPLE_DETAIL)
      if (url.endsWith('/v1/themes/thm_1/css/check') && method === 'POST') return jsonResponse({ ok: true, css_sha256: 'sha1', warnings: [], problems: [] })
      if (url.endsWith('/v1/themes/thm_1/css/approve') && method === 'POST') return jsonResponse(SAMPLE_DETAIL)
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse({
          revision: 3,
          use_theme_layout: true,
          refs: { general: null, chat: 'custom:thm_1', code: null, pulse: null },
          themes: { 'custom:thm_1': SAMPLE_DETAIL },
          missing: [],
        })
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        return jsonResponse({
          revision: 4,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        })
      }
      throw new Error(`Unexpected ${method} ${url}`)
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    await createTheme(client, { theme: SAMPLE_DOC })
    await updateTheme(client, 'thm_1', { theme: SAMPLE_DOC }, 'etag_abc')
    await deleteTheme(client, 'thm_1')
    const dupTheme = await duplicateTheme(client, 'thm_1', { name: 'Cópia' })
    expect(dupTheme.id).toBe('thm_2')
    const dupPreset = await duplicateThemePreset(client, 'manga')
    expect(dupPreset.id).toBe('thm_3')
    await getThemeDraft(client, 'thm_1')
    await updateThemeDraft(client, 'thm_1', { theme: SAMPLE_DOC, css: '' }, 'draft_1')
    await deleteThemeDraft(client, 'thm_1')
    await publishThemeDraft(client, 'thm_1', 'draft_2')
    await checkThemeCss(client, 'thm_1', 'orin-button { border-radius: 4px; }')
    await approveThemeCss(client, 'thm_1', 'sha1')
    const active = await getActiveThemes(client)
    expect(active.revision).toBe(3)
    const updated = await updateActiveThemes(client, { refs: { chat: null } })
    expect(updated.revision).toBe(4)

    for (const c of calls) {
      if (c.method !== 'GET') {
        expect(c.clientHeader, `${c.method} ${c.url} deve levar ${THEME_CLIENT_HEADER_NAME}`).toBe(THEME_CLIENT_HEADER_VALUE)
      }
    }

    const putTheme = calls.find((c) => c.url.endsWith('/v1/themes/thm_1') && c.method === 'PUT')
    expect(putTheme?.ifMatch).toBe('"etag_abc"')

    const putDraft = calls.find((c) => c.url.endsWith('/v1/themes/thm_1/draft') && c.method === 'PUT')
    expect(putDraft?.ifMatch).toBe('"draft_1"')

    const pubDraft = calls.find((c) => c.url.endsWith('/v1/themes/thm_1/draft/publish') && c.method === 'POST')
    expect(pubDraft?.ifMatch).toBe('"draft_2"')
  })

  it('suporta importTheme e uploadThemeAsset com corpo binário cru, getThemeCss, exportTheme e draft corrompido', async () => {
    const seen: Array<{ url: string; clientHeader: string | null; contentType: string | null; body: NonNullable<Parameters<typeof fetch>[1]>['body'] }> = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      seen.push({
        url,
        clientHeader: headerValue(init, THEME_CLIENT_HEADER_NAME),
        contentType: headerValue(init, 'Content-Type'),
        body: init?.body,
      })
      if (url.endsWith('/v1/themes/import')) {
        return jsonResponse({ ...SAMPLE_DETAIL, draft: { error: 'theme_corrupted' } }, 201)
      }
      if (url.endsWith('/v1/themes/thm_1/assets')) {
        return jsonResponse({ name: 'deadbeef.webp', kind: 'image', bytes: 120, width: 64, height: 64 })
      }
      if (url.endsWith('/v1/themes/thm_1/css')) {
        return new Response('/* approved */', { status: 200, headers: { 'Content-Type': 'text/css' } })
      }
      if (url.endsWith('/v1/themes/thm_404/css')) {
        return new Response(null, { status: 404 })
      }
      if (url.endsWith('/v1/themes/thm_1/export')) {
        return new Response(new Uint8Array([80, 75, 3, 4]), {
          status: 200,
          headers: { 'Content-Type': 'application/zip' },
        })
      }
      throw new Error(`Unexpected ${url}`)
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1, csrfToken: 'csrf_test' })
    const zipBlob = new Blob(['zip'], { type: 'application/zip' })
    const imported = await importTheme(client, zipBlob, { fetchImpl })
    expect(imported.id).toBe('thm_1')
    expect(imported.draft).toEqual({ error: 'theme_corrupted' })
    expect(imported.theme.name).toBe('Neon Teste')

    const imgBlob = new Blob(['img'], { type: 'image/png' })
    const asset = await uploadThemeAsset(client, 'thm_1', imgBlob, { fetchImpl })
    expect(asset.name).toBe('deadbeef.webp')

    const untypedBlob = new Blob(['raw'])
    await uploadThemeAsset(client, 'thm_1', untypedBlob, { fetchImpl })

    expect(await getThemeCss(client, 'thm_1', { fetchImpl })).toBe('/* approved */')
    expect(await getThemeCss(client, 'thm_404', { fetchImpl })).toBeNull()

    const exported = await exportTheme(client, 'thm_1', { fetchImpl })
    expect(exported.size).toBe(4)

    const importReq = seen.find((h) => h.url.endsWith('/v1/themes/import'))
    expect(importReq?.clientHeader).toBe('1')
    expect(importReq?.contentType).toBe('application/zip')
    expect(importReq?.body).toBe(zipBlob)
    expect(importReq?.body instanceof FormData).toBe(false)

    const assetReqs = seen.filter((h) => h.url.endsWith('/v1/themes/thm_1/assets'))
    expect(assetReqs).toHaveLength(2)
    expect(assetReqs[0]?.clientHeader).toBe('1')
    expect(assetReqs[0]?.contentType).toBe('image/png')
    expect(assetReqs[0]?.body).toBe(imgBlob)
    expect(assetReqs[1]?.contentType).toBe('application/octet-stream')
    expect(assetReqs[1]?.body).toBe(untypedBlob)
  })
})
