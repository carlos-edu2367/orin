import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { Location } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import { useChatVoiceAndScene } from '../hooks/useChatVoiceAndScene'

describe('useChatVoiceAndScene (Etapa 3.17)', () => {
  it('computes voiceActive reactively and notifies desktop bridge when liveVoice opens or closes', () => {
    const setVoiceActive = vi.fn()
    ;(window as { orinDesktop?: { setVoiceActive?: (active: boolean) => void } }).orinDesktop = {
      setVoiceActive,
    }
    const client = {
      request: vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) => parse({})),
    } as unknown as ApiClient
    const location = {
      pathname: '/chats/conv-1',
      search: '',
      hash: '',
      state: null,
      key: 'k1',
    } as Location

    const { result, unmount } = renderHook(() =>
      useChatVoiceAndScene({
        client,
        conversationId: 'conv-1',
        conversationPath: '/chats/conv-1',
        conversationMode: 'chat',
        conversation: null,
        messages: [],
        events: [],
        running: false,
        location,
        navigate: vi.fn(),
      }),
    )

    expect(result.current.voiceActive).toBe(false)
    expect(setVoiceActive).toHaveBeenLastCalledWith(false)

    act(() => {
      result.current.setLiveVoiceOpen(true)
    })
    expect(result.current.voiceActive).toBe(true)
    expect(setVoiceActive).toHaveBeenLastCalledWith(true)

    unmount()
    expect(setVoiceActive).toHaveBeenLastCalledWith(false)
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })
})
