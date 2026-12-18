import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { clearAttachmentDraftCacheForTests, useComposerAttachments } from '../useComposerAttachments'

function makeUploadFetch(options?: { deferUpload?: () => Promise<Response> }) {
  let seq = 0
  const deletedIds: string[] = []
  const fetchImpl = vi.fn<typeof fetch>((input, init) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    if (method === 'POST' && url.includes('/v1/uploads')) {
      if (options?.deferUpload) {
        return options.deferUpload()
      }
      seq += 1
      return Promise.resolve(
        new Response(
          JSON.stringify({
            upload_id: `up_${seq}`,
            filename: 'print.png',
            media_type: 'image/png',
            kind: 'image',
            bytes: 128,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (method === 'DELETE' && url.includes('/v1/uploads/')) {
      deletedIds.push(url.split('/v1/uploads/')[1] ?? '')
      return Promise.resolve(new Response(null, { status: 204 }))
    }
    return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
  })
  return { fetchImpl, deletedIds }
}

function Harness({ client, draftKey }: { client: ApiClient; draftKey?: string | null }) {
  const ctrl = useComposerAttachments(client, draftKey)
  return (
    <div>
      <span data-testid="count">{ctrl.attachments.length}</span>
      <span data-testid="can-send">{String(ctrl.canSend)}</span>
      <span data-testid="ready-ids">{ctrl.readyUploadIds().join(',')}</span>
      <ul>
        {ctrl.attachments.map((item) => (
          <li key={item.id} data-testid={`att-${item.filename}`}>
            <span>{item.state}</span>
            <span>{item.upload_id ?? ''}</span>
            <span>{item.previewUrl ? 'has-preview' : 'no-preview'}</span>
            <button type="button" onClick={() => ctrl.onRemoveAttachment(item.id)}>
              remove-{item.filename}
            </button>
          </li>
        ))}
      </ul>
      <button
        type="button"
        onClick={() => ctrl.onAttach([new File(['pngdata'], 'print.png', { type: 'image/png' })])}
      >
        attach
      </button>
      <button type="button" onClick={() => ctrl.reset()}>
        reset
      </button>
    </div>
  )
}

describe('useComposerAttachments', () => {
  let blobSeq = 0
  let revokedUrls: string[] = []

  beforeEach(() => {
    clearAttachmentDraftCacheForTests()
    blobSeq = 0
    revokedUrls = []
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:http://127.0.0.1/test-${++blobSeq}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => {
      revokedUrls.push(String(url))
    })
  })

  afterEach(() => {
    clearAttachmentDraftCacheForTests()
    vi.restoreAllMocks()
  })

  it('preserves staged image attachments across unmount/remount (tab switch) per draftKey', async () => {
    const user = userEvent.setup()
    const { fetchImpl } = makeUploadFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const view = render(<Harness client={client} draftKey="chat:conv_A" />)
    await user.click(screen.getByRole('button', { name: 'attach' }))

    await waitFor(() => {
      expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_1')
    })
    expect(screen.getByTestId('att-print.png')).toHaveTextContent('has-preview')

    // Unmount (simulate switching to another conversation tab)
    view.unmount()
    expect(revokedUrls).toEqual([])

    // Mount another tab -> must be isolated and empty
    const other = render(<Harness client={client} draftKey="chat:conv_B" />)
    expect(screen.getByTestId('count')).toHaveTextContent('0')
    other.unmount()

    // Return to conv_A -> staged attachment & previewUrl are intact
    render(<Harness client={client} draftKey="chat:conv_A" />)
    expect(screen.getByTestId('count')).toHaveTextContent('1')
    expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_1')
    expect(screen.getByTestId('att-print.png')).toHaveTextContent('has-preview')
  })

  it('completes an in-flight upload in cache even when unmounted before upload resolves', async () => {
    const user = userEvent.setup()
    let resolveUpload!: (res: Response) => void
    const { fetchImpl } = makeUploadFetch({
      deferUpload: () => new Promise<Response>((resolve) => { resolveUpload = resolve }),
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const view = render(<Harness client={client} draftKey="chat:conv_inflight" />)
    await user.click(screen.getByRole('button', { name: 'attach' }))
    expect(screen.getByTestId('can-send')).toHaveTextContent('false')

    // Switch tab while upload is still in flight
    view.unmount()

    await act(async () => {
      resolveUpload(
        new Response(
          JSON.stringify({
            upload_id: 'up_async',
            filename: 'print.png',
            media_type: 'image/png',
            kind: 'image',
            bytes: 128,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      await Promise.resolve()
    })

    // Return to tab -> upload resolved cleanly in cache
    render(<Harness client={client} draftKey="chat:conv_inflight" />)
    expect(screen.getByTestId('can-send')).toHaveTextContent('true')
    expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_async')
  })

  it('clears cache, deletes server upload, and revokes preview URL on remove or reset', async () => {
    const user = userEvent.setup()
    const { fetchImpl, deletedIds } = makeUploadFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const view = render(<Harness client={client} draftKey="chat:conv_clear" />)
    await user.click(screen.getByRole('button', { name: 'attach' }))
    await waitFor(() => {
      expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_1')
    })

    await user.click(screen.getByRole('button', { name: 'remove-print.png' }))
    expect(screen.getByTestId('count')).toHaveTextContent('0')
    expect(revokedUrls).toEqual(['blob:http://127.0.0.1/test-1'])
    await waitFor(() => {
      expect(deletedIds).toContain('up_1')
    })

    // Attach again and reset (simulate successful message send)
    await user.click(screen.getByRole('button', { name: 'attach' }))
    await waitFor(() => {
      expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_2')
    })
    await user.click(screen.getByRole('button', { name: 'reset' }))
    expect(screen.getByTestId('count')).toHaveTextContent('0')
    expect(revokedUrls).toContain('blob:http://127.0.0.1/test-2')

    // Remount -> remains empty
    view.unmount()
    render(<Harness client={client} draftKey="chat:conv_clear" />)
    expect(screen.getByTestId('count')).toHaveTextContent('0')
  })

  it('restores ready attachments from sessionStorage after a page reload', async () => {
    const user = userEvent.setup()
    const { fetchImpl } = makeUploadFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const view = render(<Harness client={client} draftKey="chat:conv_reload" />)
    await user.click(screen.getByRole('button', { name: 'attach' }))
    await waitFor(() => {
      expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_1')
    })
    view.unmount()

    // Snapshot sessionStorage before simulating a fresh memory state
    const snapshot = window.sessionStorage.getItem('orin.composer.attachments.v1:chat:conv_reload')
    expect(snapshot).toBeTruthy()
    clearAttachmentDraftCacheForTests()
    window.sessionStorage.setItem('orin.composer.attachments.v1:chat:conv_reload', snapshot!)

    render(<Harness client={client} draftKey="chat:conv_reload" />)
    expect(screen.getByTestId('count')).toHaveTextContent('1')
    expect(screen.getByTestId('ready-ids')).toHaveTextContent('up_1')
  })
})
