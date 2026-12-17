import { createElement, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { Location } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import type { PulseInstance } from '../../../api/pulses'
import { resetVoiceKeepAwakeForTests, setVoiceKeepAwake } from '../../../lib/voiceKeepAwake'
import { PulseLiveContext, type PulseLiveContextValue } from '../../pulse/PulseLiveContext'
import { useChatVoiceAndScene } from '../hooks/useChatVoiceAndScene'

afterEach(() => {
  resetVoiceKeepAwakeForTests()
})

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
    expect(setVoiceActive).toHaveBeenLastCalledWith(false, expect.any(String))

    act(() => {
      result.current.setLiveVoiceOpen(true)
    })
    expect(result.current.voiceActive).toBe(true)
    expect(setVoiceActive).toHaveBeenLastCalledWith(true, expect.any(String))

    unmount()
    expect(setVoiceActive).toHaveBeenLastCalledWith(false, expect.any(String))
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('B-12: mounting/unmounting chat with liveVoiceOpen=false NEVER overrides an active wake-word owner', () => {
    const setVoiceActive = vi.fn()
    ;(window as { orinDesktop?: { setVoiceActive?: (active: boolean) => void } }).orinDesktop = {
      setVoiceActive,
    }
    const client = {
      request: vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) => parse({})),
    } as unknown as ApiClient
    const location = {
      pathname: '/chats/conv-2',
      search: '',
      hash: '',
      state: null,
      key: 'k2',
    } as Location

    // GlobalWakeWordListener turns voice keep-awake ON
    setVoiceKeepAwake('global-wake-word', true)
    expect(setVoiceActive).toHaveBeenLastCalledWith(true, 'global-wake-word')
    setVoiceActive.mockClear()

    // Opening any chat with wakeWordEnabled=false (default) and liveVoiceOpen=false
    // MUST NOT call setVoiceActive(false)!
    const { unmount } = renderHook(() =>
      useChatVoiceAndScene({
        client,
        conversationId: 'conv-2',
        conversationPath: '/chats/conv-2',
        conversationMode: 'chat',
        conversation: null,
        messages: [],
        events: [],
        running: false,
        location,
        navigate: vi.fn(),
      }),
    )
    expect(setVoiceActive).not.toHaveBeenCalledWith(false, expect.any(String))

    unmount()
    expect(setVoiceActive).not.toHaveBeenCalledWith(false, expect.any(String))

    // Only when the last owner releases does setVoiceActive(false) fire
    setVoiceKeepAwake('global-wake-word', false)
    expect(setVoiceActive).toHaveBeenLastCalledWith(false, 'global-wake-word')
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('M3: resolves activePulse strictly by pulseIdOverride without falling back to primaryPulse', () => {
    const primaryPulse = {
      pulse_id: 'pulse-primary',
      user_id: 'u1',
      slug: 'primary',
      is_primary: true,
      display_name: 'Primary Pulse',
      user_nickname: null,
      response_language: null,
      template_id: null,
      role_summary: null,
      status: 'active',
      autonomy_level: 2,
      mascot_family: 'orb',
      mascot_preset: 'aura',
      mascot_config: {},
      traits: { warmth: 0.7, humor: 0.5, sarcasm: 0.2, formality: 0.3, verbosity: 0.5, candor: 0.7, energy: 0.6 },
      bond_stage: 'buddy',
      affinity_score: 0.5,
      current_mood: 'calm',
      style_notes: [],
      interaction_count: 1,
      scoped_project_ids: [],
      reflection_provider: null,
      reflection_model_id: null,
      daily_token_budget: 10000,
      tokens_used_today: 0,
      check_interval_minutes: 30,
      deep_reflect_hours: 6,
      quiet_hours: null,
      primary_conversation_id: 'conv-primary',
      pending_initiatives_count: 0,
      active_objectives_count: 0,
      suggested_objectives_count: 0,
      created_at: null,
      updated_at: null,
    } as PulseInstance

    const specialistPulse: PulseInstance = {
      ...primaryPulse,
      pulse_id: 'pulse-specialist',
      slug: 'specialist',
      is_primary: false,
      display_name: 'Research Specialist',
      primary_conversation_id: 'conv-specialist',
    }

    const client = {
      request: vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) => parse({ items: [primaryPulse] })),
    } as unknown as ApiClient
    const location = {
      pathname: '/pulse/pulse-specialist',
      search: '',
      hash: '',
      state: null,
      key: 'k3',
    } as Location

    let contextValue: PulseLiveContextValue = {
      pulses: [primaryPulse],
      primaryPulse,
      totalPendingCount: 0,
      loading: false,
      hasLoaded: true,
      refreshPulses: async () => undefined,
      upsertPulseLocal: () => undefined,
      removePulseLocal: () => undefined,
    }

    const Wrapper = ({ children }: { children: ReactNode }) =>
      createElement(PulseLiveContext.Provider, { value: contextValue }, children)

    const { result, rerender } = renderHook(
      () =>
        useChatVoiceAndScene({
          client,
          conversationId: 'conv-specialist',
          conversationPath: '/pulse/pulse-specialist',
          conversationMode: 'pulse',
          conversation: null,
          messages: [],
          events: [],
          running: false,
          location,
          navigate: vi.fn(),
          pulseIdOverride: 'pulse-specialist',
        }),
      { wrapper: Wrapper },
    )

    // Must NOT fall back to primaryPulse when pulseIdOverride is not in pulses yet
    expect(result.current.activePulse).toBeNull()

    // Once specialistPulse arrives in pulses, activePulse resolves strictly to it
    contextValue = {
      ...contextValue,
      pulses: [primaryPulse, specialistPulse],
    }
    rerender()
    expect(result.current.activePulse?.pulse_id).toBe('pulse-specialist')
    expect(result.current.pulseDisplayName).toBe('Research Specialist')
  })
})
