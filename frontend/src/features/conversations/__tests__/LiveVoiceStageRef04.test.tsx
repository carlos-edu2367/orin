import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  buildVoiceInstructions,
  LiveVoiceStage,
  mapVoicePhaseToPulseState,
  sanitizeTranscriptText,
  stateLabel,
  type LiveVoiceTranscriptItem,
} from '../LiveVoiceStage'
import type { DelegatedCodeSessionInfo, TodoItem } from '../activityTypes'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import * as ConversationsApi from '../../../api/conversations'
import * as LiveVoiceApi from '../../../api/liveVoice'
import * as PulsesApi from '../../../api/pulses'
import { I18nProvider, useI18n, type UiLocale } from '../../../i18n'
import { PulseLiveContext, type PulseLiveContextValue } from '../../pulse/PulseLiveContext'
import * as PulseNav from '../../pulse/pulseNavigation'
import { BrowserRecognition } from '../live/browserRecognition'
import { GlobalWakeWordListener } from '../live/GlobalWakeWordListener'
import { LevelMeter } from '../live/LevelMeter'
import { LIVE_FRAME_SAMPLES, MicAccessError, MicCapture } from '../live/liveAudio'
import { SpeechOutput } from '../live/liveSpeech'
import { DEFAULT_LIVE_VOICE_PREFS } from '../live/liveVoicePrefs'
import * as UseLiveVoiceModule from '../live/useLiveVoice'
import {
  resolveBrowserRecognitionLocale,
  resolveVoiceSocketLanguage,
  useLiveVoice,
} from '../live/useLiveVoice'
import { setLiveVoiceStageOpen } from '../live/wakeWord'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('LiveVoiceStage — WS4.4 (Pulse / Live Liquid Glass + Shared PulseAvatar + Multilingual Voice)', () => {
  it('mantém stateLabel retrocompatível em en (default) e pt-BR e higieniza userNickname em listening (Red-Team)', () => {
    // Default locale ('en')
    expect(stateLabel('listening')).toBe('I am listening')
    expect(stateLabel('listening', 'Orin', null, '')).toBe('I am listening')
    expect(stateLabel('listening', 'Orin', null, '   ')).toBe('I am listening')
    expect(stateLabel('listening', 'Orin', null, 'Carlos')).toBe('I am listening, Carlos.')
    expect(stateLabel('speaking', 'Nova')).toBe('Nova is speaking')

    // Red-Team ('en'): caracteres proibidos (<>{}`), pontuação final duplicada e > 40 chars
    expect(stateLabel('listening', 'Orin', null, '  <Carlos>{}`...!?  ')).toBe('I am listening, Carlos.')
    expect(stateLabel('listening', 'Orin', null, '<>{}`')).toBe('I am listening')
    const longNick = 'A'.repeat(55)
    expect(stateLabel('listening', 'Orin', null, longNick)).toBe(`I am listening, ${'A'.repeat(40)}.`)

    // Explicit locale ('pt-BR') + Red-Team sanitization
    expect(stateLabel('listening', 'Orin', null, '', 'pt-BR')).toBe('Estou ouvindo')
    expect(stateLabel('listening', 'Orin', null, 'Carlos', 'pt-BR')).toBe('Estou ouvindo, Carlos.')
    expect(stateLabel('listening', 'Orin', null, '  <Carlos>{}`...!?  ', 'pt-BR')).toBe('Estou ouvindo, Carlos.')
    expect(stateLabel('listening', 'Orin', null, '<>{}`', 'pt-BR')).toBe('Estou ouvindo')
    expect(stateLabel('listening', 'Orin', null, longNick, 'pt-BR')).toBe(`Estou ouvindo, ${'A'.repeat(40)}.`)
    expect(stateLabel('speaking', 'Nova', null, '', 'pt-BR')).toBe('Nova está falando')
  })

  it('mapeia todas as fases de LiveVoicePhase para PulseSemanticState corretamente', () => {
    expect(mapVoicePhaseToPulseState('listening')).toBe('listening')
    expect(mapVoicePhaseToPulseState('hearing')).toBe('listening')
    expect(mapVoicePhaseToPulseState('speaking')).toBe('speaking')
    expect(mapVoicePhaseToPulseState('thinking')).toBe('reflecting')
    expect(mapVoicePhaseToPulseState('transcribing')).toBe('reflecting')
    expect(mapVoicePhaseToPulseState('working')).toBe('orchestrating')
    expect(mapVoicePhaseToPulseState('muted')).toBe('paused')
    expect(mapVoicePhaseToPulseState('connecting')).toBe('observing')
    expect(mapVoicePhaseToPulseState('interrupted')).toBe('observing')
    expect(mapVoicePhaseToPulseState('error')).toBe('observing')
  })

  it('gera voiceInstructions neutras multilíngues (zero PT-BR hardcoded) e resolve idioma para socket e navegador', () => {
    const autoPrompt = buildVoiceInstructions('Nova', 'auto')
    expect(autoPrompt).toContain('Nova')
    expect(autoPrompt).toMatch(/Match the language the user speaks/i)
    expect(autoPrompt).not.toMatch(/portugu[êe]s|pt-BR|Fale SEMPRE/i)

    const emptyPrompt = buildVoiceInstructions('Nova', null)
    expect(emptyPrompt).toMatch(/Match the language the user speaks/i)

    const japanesePrompt = buildVoiceInstructions('Nova', 'ja')
    expect(japanesePrompt).toContain('Speak naturally in ja')
    expect(japanesePrompt).not.toMatch(/portugu[êe]s|pt-BR/i)

    const ptPrompt = buildVoiceInstructions('Orin', 'pt-BR')
    expect(ptPrompt).toContain('Speak naturally in pt-BR')

    expect(resolveVoiceSocketLanguage('auto')).toBe('auto')
    expect(resolveVoiceSocketLanguage('')).toBe('auto')
    expect(resolveVoiceSocketLanguage(null)).toBe('auto')
    expect(resolveVoiceSocketLanguage('en')).toBe('en')
    expect(resolveVoiceSocketLanguage('pt-BR')).toBe('pt-BR')
    expect(resolveVoiceSocketLanguage('es')).toBe('es')

    expect(resolveBrowserRecognitionLocale('en')).toBe('en-US')
    expect(resolveBrowserRecognitionLocale('pt-BR')).toBe('pt-BR')
    expect(resolveBrowserRecognitionLocale('ja')).toBe('ja-JP')
    expect(resolveBrowserRecognitionLocale('auto')).toBeTruthy()
  })

  it('renderiza header com breadcrumb Pulse / <name> · Live, pill de status do microfone e controles preservados', () => {
    const onClose = vi.fn()
    const onOpenPersonalize = vi.fn()

    render(
      <I18nProvider initialLocale="en">
        <LiveVoiceStage
          isOpen={true}
          conversationId="conv-ref04"
          companionName="Orin"
          userNickname="Carlos"
          phaseOverride="listening"
          reducedMotion={true}
          onOpenPersonalize={onOpenPersonalize}
          onClose={onClose}
        />
      </I18nProvider>,
    )

    const stage = screen.getByTestId('live-voice-stage')
    expect(stage.classList.contains('live-stage--glass')).toBe(true)

    const breadcrumb = screen.getByTestId('live-voice-breadcrumb')
    expect(breadcrumb.textContent).toContain('Pulse')
    expect(breadcrumb.textContent).toContain('/')
    expect(within(breadcrumb).getByTestId('live-voice-companion-name').textContent).toBe('Orin')
    expect(breadcrumb.textContent).toContain('Live')

    const micPill = screen.getByTestId('live-voice-mic-status-pill')
    expect(micPill.textContent).toContain('Microphone active')

    // Ao silenciar no dock, o pill do topo reflete "Microphone muted"
    const muteBtn = screen.getByTestId('live-voice-mute-button')
    expect(muteBtn.textContent).toContain('Mute microphone')
    fireEvent.click(muteBtn)
    expect(muteBtn.getAttribute('aria-pressed')).toBe('true')
    expect(muteBtn.textContent).toContain('Unmute microphone')
    expect(micPill.textContent).toContain('Microphone muted')

    // Gatilhos existentes preservados
    expect(screen.getByTestId('live-voice-active-profile-pill')).toBeTruthy()
    expect(screen.getByTestId('live-voice-open-settings-button')).toBeTruthy()
    expect(screen.getByTestId('live-voice-close-button')).toBeTruthy()
  })

  it('renderiza PulseAvatar compartilhado + halo --live-audio-level em live-voice-orb, layoutId, waveform de 31 barras e toggle de legendas', () => {
    render(
      <I18nProvider initialLocale="en">
        <LiveVoiceStage
          isOpen={true}
          conversationId="conv-ref04"
          companionName="Orin"
          userNickname="Carlos"
          mascotFamily="mascot"
          mascotPreset="orin_glass"
          avatarLayoutId="pulse-avatar-shared-1"
          phaseOverride="listening"
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const orbContainer = screen.getByTestId('live-voice-orb')
    const pulseAvatar = within(orbContainer).getByTestId('live-voice-pulse-avatar')
    expect(pulseAvatar.getAttribute('data-pulse-family')).toBe('mascot')
    expect(pulseAvatar.getAttribute('data-pulse-preset')).toBe('orin_glass')
    expect(pulseAvatar.getAttribute('data-pulse-state')).toBe('listening')
    expect(orbContainer.querySelector('.live-stage__audio-halo')).toBeTruthy()
    expect(orbContainer.querySelector('.live-orb')).toBeNull()

    expect(screen.getByTestId('live-voice-state-label').textContent).toBe('I am listening, Carlos.')

    const waveform = screen.getByTestId('live-voice-waveform')
    const bars = waveform.querySelectorAll('.live-waveform__bar')
    expect(bars.length).toBe(31)

    const edgeHeight = Number.parseFloat((bars[0] as HTMLElement).style.height)
    const centerHeight = Number.parseFloat((bars[15] as HTMLElement).style.height)
    expect(centerHeight).toBeGreaterThan(edgeHeight)

    const captions = screen.getByTestId('live-voice-captions')
    expect(captions.getAttribute('data-captions-enabled')).toBe('true')
    expect(captions.textContent).toContain('Hi Carlos, I am listening.')
    expect(captions.textContent).toContain('Speak naturally — no need to press a button.')

    const captionsToggle = screen.getByTestId('live-voice-captions-toggle')
    expect(captionsToggle.getAttribute('aria-pressed')).toBe('true')
    expect(captionsToggle.textContent).toContain('Hide live captions')

    fireEvent.click(captionsToggle)
    expect(captionsToggle.getAttribute('aria-pressed')).toBe('false')
    expect(captions.getAttribute('data-captions-enabled')).toBe('false')
    expect(captionsToggle.textContent).toContain('Show live captions')

    // Quando não há falas nem tarefas delegadas, exibe estado vazio limpo e oculta o card de tarefa
    expect(screen.getByTestId('live-voice-transcript-empty').textContent).toBe(
      'Your conversation transcript will appear here as you speak.',
    )
    expect(screen.queryByTestId('live-voice-task-card')).toBeNull()
  })

  it('renderiza coluna direita "In this conversation" com transcrição sanitizada, card de tarefa e botão Open in Orin Code, e traduz para pt-BR', () => {
    const onOpenCodeSession = vi.fn()
    const transcriptItems: LiveVoiceTranscriptItem[] = [
      {
        id: 't-1',
        role: 'user',
        content: 'How is the landing page looking?',
        timestamp: '14:26',
      },
      {
        id: 't-2',
        role: 'assistant',
        content:
          '<speak>The preview is ready.</speak> ```ts\nconst secret = 42;\n``` **Want to take a look?** ' +
          'X'.repeat(500),
        timestamp: '14:27',
      },
    ]
    const todos: TodoItem[] = [
      { id: '1', content: 'Page structure', status: 'completed' },
      { id: '2', content: 'Hero sections', status: 'completed' },
      { id: '3', content: 'Content review', status: 'completed' },
      { id: '4', content: 'Publish', status: 'pending' },
    ]
    const delegatedCodeSession: DelegatedCodeSessionInfo = {
      code_conversation_id: 'code-conv-77',
      goal: 'Landing page launch',
      status: 'running',
      completed_todo_count: 3,
      total_todo_count: 4,
    }

    function LocaleTrigger() {
      const { setLocale } = useI18n()
      return (
        <button type="button" data-testid="test-switch-pt-br" onClick={() => setLocale('pt-BR', { persist: false })}>
          pt-BR
        </button>
      )
    }

    const { rerender } = render(
      <I18nProvider initialLocale="en">
        <LocaleTrigger />
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          userNickname="Carlos"
          orbThemeId="ocean"
          phaseOverride="working"
          reducedMotion={true}
          transcriptItems={transcriptItems}
          todos={todos}
          delegatedCodeSession={delegatedCodeSession}
          onOpenCodeSession={onOpenCodeSession}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    // Legacy orbThemeId 'ocean' maps to orb/prism via resolveMascotFromLegacyOrbTheme
    const pulseAvatar = screen.getByTestId('live-voice-pulse-avatar')
    expect(pulseAvatar.getAttribute('data-pulse-family')).toBe('orb')
    expect(pulseAvatar.getAttribute('data-pulse-preset')).toBe('prism')
    expect(pulseAvatar.getAttribute('data-pulse-state')).toBe('orchestrating')

    const sidePanel = screen.getByTestId('live-voice-side-panel')
    expect(sidePanel).toBeTruthy()

    const transcriptList = within(sidePanel).getByTestId('live-voice-transcript-list')
    expect(transcriptList.textContent).toContain('In this conversation')
    expect(transcriptList.textContent).toContain('You')
    expect(transcriptList.textContent).toContain('How is the landing page looking?')
    expect(transcriptList.textContent).toContain('The preview is ready.')
    expect(transcriptList.textContent).not.toContain('<speak>')
    expect(transcriptList.textContent).not.toContain('const secret')
    expect(transcriptList.textContent).toContain('…')

    const taskCard = within(sidePanel).getByTestId('live-voice-task-card')
    expect(taskCard.textContent).toContain('Landing page launch')
    expect(taskCard.textContent).toContain('3/4 · In progress')
    expect(taskCard.textContent).toContain('Page structure')
    expect(taskCard.textContent).toContain('Publish')

    const progressBar = within(taskCard).getByTestId('live-voice-task-progress-bar')
    expect(progressBar.getAttribute('aria-valuenow')).toBe('75')

    const openCodeBtn = within(taskCard).getByTestId('live-voice-open-in-code')
    expect(openCodeBtn.textContent).toContain('Open in Orin Code')
    fireEvent.click(openCodeBtn)
    expect(onOpenCodeSession).toHaveBeenCalledWith('code-conv-77')

    // Troca ao vivo para pt-BR reflete todas as strings localizadas
    fireEvent.click(screen.getByTestId('test-switch-pt-br'))
    rerender(
      <I18nProvider initialLocale="en">
        <LocaleTrigger />
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          userNickname="Carlos"
          orbThemeId="ocean"
          phaseOverride="listening"
          reducedMotion={true}
          transcriptItems={transcriptItems}
          todos={todos}
          delegatedCodeSession={delegatedCodeSession}
          onOpenCodeSession={onOpenCodeSession}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    expect(screen.getByTestId('live-voice-breadcrumb').textContent).toContain('Ao vivo')
    expect(screen.getByTestId('live-voice-state-label').textContent).toBe('Estou ouvindo, Carlos.')
    expect(screen.getByTestId('live-voice-transcript-list').textContent).toContain('Nesta conversa')
    expect(screen.getByTestId('live-voice-transcript-list').textContent).toContain('Você')
    expect(screen.getByTestId('live-voice-task-card').textContent).toContain('3/4 · Em andamento')
    expect(screen.getByTestId('live-voice-open-in-code').textContent).toContain('Abrir no Orin Code')
  })

  it('protege contra divisão por zero quando total_todo_count é 0 e não falha sem onOpenCodeSession (Red-Team)', () => {
    render(
      <I18nProvider initialLocale="en">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          reducedMotion={true}
          todos={[]}
          delegatedCodeSession={{
            code_conversation_id: 'code-empty',
            goal: ' Initial setup ',
            status: 'running',
            completed_todo_count: 0,
            total_todo_count: 0,
          }}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const taskCard = screen.getByTestId('live-voice-task-card')
    expect(taskCard.textContent).toContain('0/0 · In progress')
    const progressBar = within(taskCard).getByTestId('live-voice-task-progress-bar')
    expect(progressBar.getAttribute('aria-valuenow')).toBe('0')

    expect(() => {
      fireEvent.click(within(taskCard).getByTestId('live-voice-open-in-code'))
    }).not.toThrow()
  })

  it('enumera dispositivos audiooutput no seletor de saída e mantém fallback seguro se mediaDevices falhar ou não existir (Red-Team)', async () => {
    const onClose = vi.fn()
    const addEventListener = vi.fn()
    const removeEventListener = vi.fn()
    const enumerateDevices = vi.fn().mockResolvedValue([
      { kind: 'audioinput', deviceId: 'mic-1', label: 'USB Microphone' },
      { kind: 'audiooutput', deviceId: 'spk-mac', label: 'Speakers (MacBook)' },
      { kind: 'audiooutput', deviceId: 'spk-airpods', label: 'AirPods Pro' },
    ])

    Object.defineProperty(navigator, 'mediaDevices', {
      value: {
        enumerateDevices,
        addEventListener,
        removeEventListener,
      },
      configurable: true,
      writable: true,
    })

    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          reducedMotion={true}
          onClose={onClose}
        />
      </I18nProvider>,
    )

    const picker = screen.getByTestId('live-voice-speaker-picker')
    await waitFor(() => {
      expect(picker.textContent).toContain('Speakers (MacBook)')
      expect(picker.textContent).toContain('AirPods Pro')
    })
    expect(addEventListener).toHaveBeenCalledWith('devicechange', expect.any(Function))

    // Botão encerrar no dock chama onClose
    const endBtn = screen.getByTestId('live-voice-end-call-button')
    expect(endBtn.textContent).toContain('End call')
    fireEvent.click(endBtn)
    expect(onClose).toHaveBeenCalledTimes(1)

    // Controles de compatibilidade permanecem no dock
    expect(screen.getByTestId('live-mic-meter')).toBeTruthy()
    expect(screen.getByTestId('live-voice-barge-in-button')).toBeTruthy()
    const pttBtn = screen.getByTestId('live-voice-ptt-button')
    expect(pttBtn).toBeTruthy()
    fireEvent.click(pttBtn)
    expect(pttBtn.getAttribute('aria-pressed')).toBe('true')
    expect(pttBtn.textContent).toContain('Release to send')

    unmount()
    expect(removeEventListener).toHaveBeenCalledWith('devicechange', expect.any(Function))

    // Red-Team: enumerateDevices rejeitando com NotAllowedError
    Object.defineProperty(navigator, 'mediaDevices', {
      value: {
        enumerateDevices: vi.fn().mockRejectedValue(new DOMException('Permission denied', 'NotAllowedError')),
      },
      configurable: true,
      writable: true,
    })

    render(
      <I18nProvider initialLocale="en">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const fallbackPicker = screen.getByTestId('live-voice-speaker-picker')
    expect(fallbackPicker.textContent).toContain('Speakers (Default)')
  })

  it('GlobalWakeWordListener em standby desativa headphoneMode (AGC), ignora cliques curtos de 2 frames cercados de silêncio e só chama wake-check com >= 6 frames vocais (RMS >= 0.020 e pico >= 0.025)', async () => {
    window.localStorage.removeItem('orin.live-voice.prefs.v1')
    setLiveVoiceStageOpen(false)

    Object.defineProperty(navigator, 'mediaDevices', {
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [], getAudioTracks: () => [] }),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
      configurable: true,
      writable: true,
    })

    let capturedOnFrame: ((frame: Int16Array, rms: number) => void) | undefined
    let capturedHeadphoneMode: boolean | undefined
    vi.spyOn(MicCapture, 'open').mockImplementation(async (opts) => {
      capturedOnFrame = opts?.onFrame
      capturedHeadphoneMode = opts?.headphoneMode
      return {
        level: 0,
        deviceLabel: 'Mic Standby',
        close: vi.fn(),
      } as unknown as MicCapture
    })

    vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue({
      ...LiveVoiceApi.UNAVAILABLE_CAPABILITIES,
      stt: {
        ...LiveVoiceApi.UNAVAILABLE_CAPABILITIES.stt,
        local_sidecar: {
          available: true,
          reason: '',
          modelId: 'faster-whisper-large-v3-turbo',
          models: [],
          voices: [],
        },
      },
      recommendedStt: 'local_sidecar',
    })

    const checkWakeWordSpy = vi.spyOn(LiveVoiceApi, 'checkWakeWord').mockResolvedValue({
      matched: false,
      wake_variant: '',
      command_remainder: '',
      confidence: 0,
      transcript: '',
    })

    const fakeClient = {
      request: vi.fn().mockResolvedValue(null),
      createMutationIntent: () => ({ idempotencyKey: 'k-wake-standby' }),
    } as unknown as ApiClient

    try {
      render(
        <MemoryRouter initialEntries={['/']}>
          <GlobalWakeWordListener client={fakeClient} />
        </MemoryRouter>,
      )

      await waitFor(() => expect(capturedOnFrame).toBeDefined())
      expect(capturedHeadphoneMode).toBe(false)

      const silenceFrame = new Int16Array(LIVE_FRAME_SAMPLES).fill(5) // RMS ~ 0.00015
      const clickFrame = new Int16Array(LIVE_FRAME_SAMPLES).fill(2000) // RMS ~ 0.061 (>= 0.025)
      const lowNoiseFrame = new Int16Array(LIVE_FRAME_SAMPLES).fill(500) // RMS ~ 0.015 (< 0.020, mas > threshold 0.0145)

      // 1. Pre-roll de silêncio (10 frames) + clique curto de 2 frames (64ms) + 20 frames de silêncio
      act(() => {
        for (let i = 0; i < 10; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
        for (let i = 0; i < 2; i += 1) {
          capturedOnFrame?.(clickFrame, 0.061)
        }
        for (let i = 0; i < 20; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
      })
      expect(checkWakeWordSpy).not.toHaveBeenCalled()

      // 2. Mesmo se o EnergyVad abrir utterance com 2 frames de clique + 4 frames de ruído baixo (25+ frames totais com pre-roll/post-roll),
      // inspectSpeechFrames rejeita pois há apenas 2 frames com frameRms >= 0.020 (< 6).
      act(() => {
        for (let i = 0; i < 10; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
        for (let i = 0; i < 2; i += 1) {
          capturedOnFrame?.(clickFrame, 0.061)
        }
        for (let i = 0; i < 4; i += 1) {
          capturedOnFrame?.(lowNoiseFrame, 0.016)
        }
        for (let i = 0; i < 20; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
      })
      expect(checkWakeWordSpy).not.toHaveBeenCalled()

      // 2b. Adversarial: 8 frames com RMS ~0.021 (>= 0.020) mas peakRms < 0.025 (int16 = 700 -> 0.02136) NÃO dispara wake-check
      const borderlineVoicedFrame = new Int16Array(LIVE_FRAME_SAMPLES).fill(700)
      act(() => {
        for (let i = 0; i < 8; i += 1) {
          capturedOnFrame?.(borderlineVoicedFrame, 0.0213)
        }
        for (let i = 0; i < 20; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
      })
      expect(checkWakeWordSpy).not.toHaveBeenCalled()

      // 3. Fala real com >= 6 frames vocais (8 frames com RMS ~0.061 >= 0.025) seguida de silêncio dispara checkWakeWord
      act(() => {
        for (let i = 0; i < 8; i += 1) {
          capturedOnFrame?.(clickFrame, 0.061)
        }
        for (let i = 0; i < 18; i += 1) {
          capturedOnFrame?.(silenceFrame, 0.00015)
        }
      })

      await waitFor(() => expect(checkWakeWordSpy).toHaveBeenCalledTimes(1))
    } finally {
      setLiveVoiceStageOpen(false)
    }
  })

  it.each([
    ['en', 'en-US'],
    ['es', 'es-ES'],
    ['pt-BR', 'pt-BR'],
  ] as const)(
    'GlobalWakeWordListener parametriza BrowserRecognition para responseLanguage="%s" (%s) e abre a conversa via openPulseConversation (INFO-2)',
    async (responseLanguage, expectedLocale) => {
      window.localStorage.removeItem('orin.live-voice.prefs.v1')
      setLiveVoiceStageOpen(false)

      const capturedLangs: string[] = []
      class FakeSpeechRecognition {
        lang = ''
        continuous = false
        interimResults = false
        onresult: ((ev: unknown) => void) | null = null
        onerror: ((ev: unknown) => void) | null = null
        onend: (() => void) | null = null
        start() {
          capturedLangs.push(this.lang)
        }
        stop() {}
        abort() {}
      }

      const w = window as Window & { SpeechRecognition?: unknown }
      const originalSpeechRec = w.SpeechRecognition
      const originalMediaDevices = navigator.mediaDevices
      w.SpeechRecognition = FakeSpeechRecognition
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        writable: true,
        value: {
          getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [], getAudioTracks: () => [] }),
          enumerateDevices: vi.fn().mockResolvedValue([]),
        },
      })

      vi.spyOn(MicCapture, 'open').mockResolvedValue({
        level: 0,
        deviceLabel: 'Mic Standby',
        close: vi.fn(),
      } as unknown as MicCapture)
      vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue(
        LiveVoiceApi.UNAVAILABLE_CAPABILITIES,
      )

      const samplePulse: PulsesApi.PulseInstance = {
        pulse_id: `pulse-primary-${responseLanguage}`,
        user_id: 'local-user',
        slug: 'primary',
        is_primary: true,
        display_name: 'Orin',
        user_nickname: 'Carlos',
        response_language: responseLanguage,
        template_id: null,
        role_summary: 'Primary companion',
        status: 'active',
        autonomy_level: 2,
        mascot_family: 'orb',
        mascot_preset: 'aura',
        mascot_config: {},
        traits: {
          warmth: 0.72,
          humor: 0.55,
          sarcasm: 0.3,
          formality: 0.25,
          verbosity: 0.45,
          candor: 0.75,
          energy: 0.6,
        },
        bond_stage: 'close_friend',
        affinity_score: 70,
        current_mood: 'focused',
        style_notes: [],
        interaction_count: 5,
        scoped_project_ids: [],
        reflection_provider: null,
        reflection_model_id: null,
        daily_token_budget: 250_000,
        tokens_used_today: 1000,
        check_interval_minutes: 30,
        deep_reflect_hours: 6,
        quiet_hours: null,
        primary_conversation_id: `pulse-conv-${responseLanguage}`,
        pending_initiatives_count: 0,
        active_objectives_count: 1,
        suggested_objectives_count: 0,
        created_at: '2026-10-20T10:00:00Z',
        updated_at: '2026-10-27T15:00:00Z',
      }

      const pulseLiveValue: PulseLiveContextValue = {
        pulses: [samplePulse],
        primaryPulse: samplePulse,
        totalPendingCount: 0,
        loading: false,
        refreshPulses: vi.fn().mockResolvedValue(undefined),
        upsertPulseLocal: vi.fn(),
        removePulseLocal: vi.fn(),
      }

      const openPulseSpy = vi.spyOn(PulseNav, 'openPulseConversation')
      const ensurePulseConvSpy = vi
        .spyOn(PulsesApi, 'ensurePulseConversation')
        .mockResolvedValue({
          conversation_id: `pulse-conv-${responseLanguage}`,
          title: 'Orin',
          mode: 'pulse',
          pulse: samplePulse,
          conversation: {
            conversation_id: `pulse-conv-${responseLanguage}`,
            title: 'Orin',
            mode: 'pulse',
          },
        })

      const fakeClient = {
        request: vi.fn().mockResolvedValue({ items: [samplePulse] }),
        createMutationIntent: () => ({ idempotencyKey: `k-wake-${responseLanguage}` }),
      } as unknown as ApiClient

      function RouteProbe() {
        const loc = useLocation()
        return (
          <output data-testid="wake-route-probe">
            {`${loc.pathname}|${JSON.stringify(loc.state)}`}
          </output>
        )
      }

      const openEvents: Array<{ conversationId: string; commandRemainder: string }> = []
      const onOpenLive = (ev: Event) => {
        openEvents.push((ev as CustomEvent).detail)
      }
      window.addEventListener('orin:open-friend-live', onOpenLive)

      try {
        render(
          <MemoryRouter initialEntries={['/']}>
            <PulseLiveContext.Provider value={pulseLiveValue}>
              <GlobalWakeWordListener client={fakeClient} />
              <Routes>
                <Route path="*" element={<RouteProbe />} />
              </Routes>
            </PulseLiveContext.Provider>
          </MemoryRouter>,
        )

        await waitFor(() => expect(capturedLangs.length).toBeGreaterThan(0))
        expect(capturedLangs[0]).toBe(expectedLocale)

        act(() => {
          window.dispatchEvent(
            new CustomEvent('orin:simulate-wake-word', {
              detail: { transcript: 'Hey Orin, open build status' },
            }),
          )
        })

        await waitFor(() => expect(openPulseSpy).toHaveBeenCalledTimes(1))
        expect(ensurePulseConvSpy).toHaveBeenCalledWith(fakeClient, samplePulse.pulse_id)
        await waitFor(() => {
          const probe = screen.getByTestId('wake-route-probe').textContent ?? ''
          expect(probe).toContain(`/chats/pulse-conv-${responseLanguage}`)
          expect(probe).toContain('"openLiveVoice":true')
          expect(probe).toContain('"initialLiveUtterance":"open build status"')
        })
        expect(openEvents).toEqual([
          {
            conversationId: `pulse-conv-${responseLanguage}`,
            commandRemainder: 'open build status',
          },
        ])
      } finally {
        window.removeEventListener('orin:open-friend-live', onOpenLive)
        if (originalSpeechRec === undefined) {
          delete w.SpeechRecognition
        } else {
          w.SpeechRecognition = originalSpeechRec
        }
        Object.defineProperty(navigator, 'mediaDevices', {
          configurable: true,
          writable: true,
          value: originalMediaDevices,
        })
        setLiveVoiceStageOpen(false)
      }
    },
  )

  it('SpeechOutput.speakSystem respeita lang en-US e es-ES sem nunca forçar pt-BR', () => {
    const spokenUtterances: Array<{ text: string; voice: SpeechSynthesisVoice | null; lang: string }> = []
    class FakeUtterance {
      text: string
      voice: SpeechSynthesisVoice | null = null
      lang = ''
      rate = 1
      pitch = 1
      onboundary: ((ev: { charIndex: number }) => void) | null = null
      onend: (() => void) | null = null
      onerror: (() => void) | null = null
      constructor(text: string) {
        this.text = text
      }
    }

    const ptBrVoice = {
      voiceURI: 'ms-francisca-pt-br',
      name: 'Microsoft Francisca',
      lang: 'pt-BR',
      localService: true,
      default: false,
    } as SpeechSynthesisVoice
    const enUsVoice = {
      voiceURI: 'ms-aria-en-us',
      name: 'Microsoft Aria',
      lang: 'en-US',
      localService: true,
      default: false,
    } as SpeechSynthesisVoice
    const esEsVoice = {
      voiceURI: 'ms-elvira-es-es',
      name: 'Microsoft Elvira',
      lang: 'es-ES',
      localService: true,
      default: false,
    } as SpeechSynthesisVoice

    let availableVoices: SpeechSynthesisVoice[] = [ptBrVoice, enUsVoice, esEsVoice]

    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
    Object.defineProperty(window, 'SpeechSynthesisUtterance', {
      value: FakeUtterance,
      configurable: true,
      writable: true,
    })
    Object.defineProperty(window, 'speechSynthesis', {
      value: {
        speaking: false,
        pending: false,
        getVoices: () => availableVoices,
        speak: (u: FakeUtterance) => {
          spokenUtterances.push(u)
          u.onend?.()
        },
        cancel: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      },
      configurable: true,
      writable: true,
    })

    const output = new SpeechOutput({}, { voiceUri: null, rate: 1, pitch: 1 })
    output.speakSystem('Hello from Orin', 'en-US')
    output.speakSystem('Hola desde Orin', 'es-ES')

    expect(spokenUtterances[0].voice?.voiceURI).toBe('ms-aria-en-us')
    expect(spokenUtterances[0].lang).toBe('en-US')
    expect(spokenUtterances[1].voice?.voiceURI).toBe('ms-elvira-es-es')
    expect(spokenUtterances[1].lang).toBe('es-ES')

    // Even when only a pt-BR voice is installed, requesting es-ES must NOT force pt-BR
    availableVoices = [ptBrVoice]
    output.speakSystem('Sin voz española instalada', 'es-ES')
    expect(spokenUtterances[2].voice).toBeNull()
    expect(spokenUtterances[2].lang).toBe('es-ES')
    expect(spokenUtterances[2].lang).not.toBe('pt-BR')
  })

  it.each<[UiLocale, { denied: RegExp; notFound: RegExp; busy: RegExp; noStt: RegExp; unauthorized: RegExp; browserNet: RegExp }]>([
    [
      'en',
      {
        denied: /microphone access was blocked/i,
        notFound: /no microphone was found/i,
        busy: /in use by another app/i,
        noStt: /no speech recognition engine is ready/i,
        unauthorized: /your session expired\. sign in again/i,
        browserNet: /browser speech recognition is unavailable/i,
      },
    ],
    [
      'pt-BR',
      {
        denied: /acesso ao microfone foi bloqueado/i,
        notFound: /nenhum microfone encontrado/i,
        busy: /usado por outro aplicativo/i,
        noStt: /nenhum jeito de te ouvir/i,
        unauthorized: /sua sessão expirou\. entre novamente/i,
        browserNet: /reconhecimento do navegador não está disponível/i,
      },
    ],
  ])(
    'localiza erros de microfone, BrowserRecognition, no_stt e unauthorized em %s sem copy proibida',
    async (locale, expected) => {
      const originalMediaDevices = navigator.mediaDevices
      const originalAudioContext = (window as unknown as { AudioContext?: unknown }).AudioContext
      const originalSpeechRec = (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition

      try {
        // Provide a minimal AudioContext so MicCapture.open reaches getUserMedia
        Object.defineProperty(window, 'AudioContext', {
          value: class FakeAudioContext {},
          configurable: true,
          writable: true,
        })

        // 1. MicAccessError localized messages
        const failMic = async (domErrorName: string) => {
          Object.defineProperty(navigator, 'mediaDevices', {
            configurable: true,
            writable: true,
            value: {
              getUserMedia: vi.fn().mockRejectedValue(new DOMException('fail', domErrorName)),
            },
          })
          try {
            await MicCapture.open({ locale })
            return null
          } catch (err) {
            return err
          }
        }

        const deniedErr = await failMic('NotAllowedError')
        expect(deniedErr).toBeInstanceOf(MicAccessError)
        expect((deniedErr as MicAccessError).state).toBe('denied')
        expect((deniedErr as MicAccessError).message).toMatch(expected.denied)

        const notFoundErr = await failMic('NotFoundError')
        expect(notFoundErr).toBeInstanceOf(MicAccessError)
        expect((notFoundErr as MicAccessError).state).toBe('unavailable')
        expect((notFoundErr as MicAccessError).message).toMatch(expected.notFound)

        const busyErr = await failMic('NotReadableError')
        expect(busyErr).toBeInstanceOf(MicAccessError)
        expect((busyErr as MicAccessError).state).toBe('error')
        expect((busyErr as MicAccessError).message).toMatch(expected.busy)

        // 2. BrowserRecognition localized error
        const errors: Array<{ code: string; message: string }> = []
        let createdRec: { onerror: ((ev: { error: string }) => void) | null } | null = null
        const captureRec = (rec: { onerror: ((ev: { error: string }) => void) | null }) => {
          createdRec = rec
        }
        Object.defineProperty(window, 'SpeechRecognition', {
          configurable: true,
          writable: true,
          value: class FakeRec {
            lang = ''
            continuous = false
            interimResults = false
            onresult = null
            onerror: ((ev: { error: string }) => void) | null = null
            onend = null
            start() {
              captureRec(this)
            }
            stop() {}
            abort() {}
          },
        })
        const br = new BrowserRecognition(
          {
            onInterim: () => {},
            onFinal: () => {},
            onError: (code, message) => errors.push({ code, message }),
          },
          locale === 'pt-BR' ? 'pt-BR' : 'en-US',
          locale,
        )
        br.start()
        createdRec!.onerror?.({ error: 'network' })
        expect(errors[0].code).toBe('network')
        expect(errors[0].message).toMatch(expected.browserNet)
        br.stop()

        // 3. useLiveVoice no_stt + unauthorized localized issues
        let onStatusCb: ((status: 'connecting' | 'open' | 'closed' | 'unauthorized') => void) | undefined
        vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, _onEvent, opts) => {
          onStatusCb = opts?.onStatus
          return {
            isOpen: () => true,
            sendConfig: vi.fn(),
            sendPcmFrame: vi.fn(),
            sendSpeechEnd: vi.fn(),
            sendAudioReset: vi.fn(),
            sendSpeakText: vi.fn(() => true),
            sendPlaybackProgress: vi.fn(),
            sendBargeIn: vi.fn(),
            close: vi.fn(),
          }
        })
        vi.spyOn(MicCapture, 'open').mockResolvedValue({
          level: 0,
          close: vi.fn(),
        } as unknown as MicCapture)

        // Make browserRecognition unsupported so sttEngine resolves to null -> triggers no_stt
        delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition

        const fakeClient = {
          socketCsrfToken: () => 'csrf-token',
        } as unknown as ApiClient

        const wrapper = ({ children }: { children: ReactNode }) => (
          <I18nProvider initialLocale={locale}>{children}</I18nProvider>
        )

        const { result } = renderHook(
          () =>
            useLiveVoice({
              active: true,
              conversationId: `conv-i18n-${locale}`,
              client: fakeClient,
              prefs: DEFAULT_LIVE_VOICE_PREFS,
              capabilities: LiveVoiceApi.UNAVAILABLE_CAPABILITIES,
              assistantSpeech: [],
              assistantBusy: false,
              onUtterance: vi.fn(),
            }),
          { wrapper },
        )

        await waitFor(() => {
          expect(result.current.issue?.code).toBe('no_stt')
        })
        expect(result.current.issue?.message).toMatch(expected.noStt)
        if (locale === 'en') {
          expect(result.current.issue?.message).not.toMatch(/Nenhum|microfone|página/i)
        }

        act(() => {
          onStatusCb?.('unauthorized')
        })
        expect(result.current.issue?.code).toBe('unauthorized')
        expect(result.current.issue?.message).toMatch(expected.unauthorized)
        expect(result.current.issue?.message).not.toMatch(/recarregue a página|reload the page/i)
      } finally {
        Object.defineProperty(navigator, 'mediaDevices', {
          configurable: true,
          writable: true,
          value: originalMediaDevices,
        })
        Object.defineProperty(window, 'AudioContext', {
          value: originalAudioContext,
          configurable: true,
          writable: true,
        })
        if (originalSpeechRec === undefined) {
          delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition
        } else {
          Object.defineProperty(window, 'SpeechRecognition', {
            value: originalSpeechRec,
            configurable: true,
            writable: true,
          })
        }
      }
    },
  )

  it('LevelMeter renderiza localizado em en e pt-BR e preserva override de label', () => {
    const enView = render(
      <I18nProvider initialLocale="en">
        <LevelMeter level={() => 0} disabled />
      </I18nProvider>,
    )
    expect(screen.getByTestId('live-mic-meter')).toHaveAttribute('aria-label', 'Microphone level')
    expect(screen.getByTestId('live-mic-verdict')).toHaveTextContent('Microphone muted')
    enView.unmount()

    const ptView = render(
      <I18nProvider initialLocale="pt-BR">
        <LevelMeter level={() => 0} disabled />
      </I18nProvider>,
    )
    expect(screen.getByTestId('live-mic-meter')).toHaveAttribute('aria-label', 'Nível do microfone')
    expect(screen.getByTestId('live-mic-verdict')).toHaveTextContent('Microfone desligado')
    ptView.unmount()

    render(
      <I18nProvider initialLocale="en">
        <LevelMeter level={() => 0} label="Custom test mic" />
      </I18nProvider>,
    )
    expect(screen.getByTestId('live-mic-meter')).toHaveAttribute('aria-label', 'Custom test mic')
    expect(screen.getByTestId('live-mic-verdict')).toHaveTextContent(
      'No sound detected — check the selected microphone',
    )
  })

  it('LiveVoiceStage pausa loops rAF de waveform e halo quando janela está oculta ou data-window-active="false"', async () => {
    const rafCallbacks = new Map<number, (time: number) => void>()
    let nextRafId = 1
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      const id = nextRafId++
      rafCallbacks.set(id, cb)
      return id
    })
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => {
      rafCallbacks.delete(id)
    })

    const originalWindowActive = document.documentElement.dataset.windowActive
    document.documentElement.dataset.windowActive = 'false'

    try {
      const { unmount } = render(
        <I18nProvider initialLocale="en">
          <LiveVoiceStage
            isOpen
            phaseOverride="listening"
            reducedMotion={false}
            onClose={vi.fn()}
          />
        </I18nProvider>,
      )

      const waveform = screen.getByTestId('live-voice-waveform')
      // When data-window-active="false", LiveVoiceStage waveform & halo rAF loops must not schedule or write styles
      const countWhileInactive = rafSpy.mock.calls.length
      expect(waveform.style.getPropertyValue('--waveform-level')).toBe('')

      // Activating window resumes rAF scheduling
      act(() => {
        document.documentElement.dataset.windowActive = 'true'
      })

      await waitFor(() => {
        expect(rafSpy.mock.calls.length).toBeGreaterThan(countWhileInactive)
      })

      // Run scheduled frames while active
      const pending = Array.from(rafCallbacks.values())
      rafCallbacks.clear()
      for (const cb of pending) cb(performance.now())
      expect(waveform.style.getPropertyValue('--waveform-level')).not.toBe('')

      // Setting data-window-active="false" cancels active rAF handles
      const cancelsBefore = cancelSpy.mock.calls.length
      act(() => {
        document.documentElement.dataset.windowActive = 'false'
      })
      await waitFor(() => {
        expect(cancelSpy.mock.calls.length).toBeGreaterThan(cancelsBefore)
      })
      unmount()
    } finally {
      if (originalWindowActive === undefined) {
        delete document.documentElement.dataset.windowActive
      } else {
        document.documentElement.dataset.windowActive = originalWindowActive
      }
    }
  })

  it('WS-5: não renderiza card de tarefas com todos de turno concluído (assistantBusy=false) e só mostra "Abrir no Orin Code" com code_conversation_id', () => {
    const staleTodos: TodoItem[] = [
      { id: '1', content: 'Passo antigo 1', status: 'completed' },
      { id: '2', content: 'Passo antigo 2', status: 'in_progress' },
      { id: '3', content: 'Passo antigo 3', status: 'pending' },
    ]

    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          assistantBusy={false}
          todos={staleTodos}
          delegatedCodeSession={null}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    // Sem sessão delegada ativa e sem assistantBusy, painel "Nesta conversa" fica 100% limpo
    expect(screen.queryByTestId('live-voice-task-card')).toBeNull()

    // Sessão delegada já concluída também não renderiza o card
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          assistantBusy={false}
          todos={staleTodos}
          delegatedCodeSession={{
            code_conversation_id: 'code-old',
            goal: 'Tarefa antiga',
            status: 'completed',
            completed_todo_count: 3,
            total_todo_count: 3,
          }}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )
    expect(screen.queryByTestId('live-voice-task-card')).toBeNull()

    // Com assistantBusy=true e todos ativos (sem delegatedCodeSession): mostra card recolhível mas SEM botão "Abrir no Orin Code"
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="working"
          assistantBusy={true}
          todos={staleTodos}
          delegatedCodeSession={null}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )
    const taskCard = screen.getByTestId('live-voice-task-card')
    expect(taskCard).toBeTruthy()
    expect(within(taskCard).queryByTestId('live-voice-open-in-code')).toBeNull()

    // Chevron recolhe e expande o card de tarefa
    const toggleBtn = within(taskCard).getByTestId('live-voice-task-card-toggle')
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('true')
    fireEvent.click(toggleBtn)
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('false')
    expect(taskCard.textContent).not.toContain('Passo antigo 1')
    fireEvent.click(toggleBtn)
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('true')
    expect(taskCard.textContent).toContain('Passo antigo 1')

    // Com delegatedCodeSession ativa contendo code_conversation_id: exibe "Abrir no Orin Code"
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="working"
          assistantBusy={false}
          todos={staleTodos}
          delegatedCodeSession={{
            code_conversation_id: 'code-active-42',
            goal: 'Refatoração ativa',
            status: 'running',
            completed_todo_count: 1,
            total_todo_count: 3,
          }}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )
    expect(screen.getByTestId('live-voice-open-in-code')).toBeTruthy()
  })

  it('WS-5: "Nesta conversa" não duplica userText após resposta do assistente, preserva até 480 chars e não usa <main> aninhado', () => {
    const mediumText = 'A'.repeat(320)
    expect(sanitizeTranscriptText(mediumText)).toBe(mediumText)
    expect(sanitizeTranscriptText('B'.repeat(520)).endsWith('…')).toBe(true)

    const setSpeakerSpy = vi.fn()
    const baseController = {
      phase: 'listening' as const,
      sttEngine: 'cohere_stt' as const,
      ttsEngine: 'libra_tts' as const,
      ttsModelId: 'libra',
      ttsVoice: 'pt-BR-female',
      ttsStyle: null,
      ttsPace: 'normal' as const,
      orchestrationMode: 'server' as const,
      workingLabel: null,
      userText: 'Oi Orin, tudo bem?',
      assistantText: 'Tudo ótimo por aqui!',
      assistantCharIndex: 0,
      issue: null,
      muted: false,
      setMuted: vi.fn(),
      interrupt: vi.fn(),
      setPushToTalkHeld: vi.fn(),
      setSpeakerDeviceId: setSpeakerSpy,
      micLevel: () => 0,
      outputLevel: () => 0,
      thinkingAudio: () => false,
      dismissIssue: vi.fn(),
    }

    const useLiveVoiceSpy = vi
      .spyOn(UseLiveVoiceModule, 'useLiveVoice')
      .mockReturnValue(baseController as unknown as ReturnType<typeof useLiveVoice>)

    const transcriptItems: LiveVoiceTranscriptItem[] = [
      { id: 'm-1', role: 'user', content: 'Oi Orin,   tudo bem?', timestamp: '14:10' },
      { id: 'm-2', role: 'assistant', content: 'Tudo ótimo por aqui!', timestamp: '14:10' },
    ]

    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          transcriptItems={transcriptItems}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const stage = screen.getByTestId('live-voice-stage')
    // Sem <main> aninhado
    expect(stage.querySelector('main')).toBeNull()
    expect(stage.querySelector('section.live-stage__center')).toBeTruthy()

    // Em listening (ocioso após resposta), userText antigo NÃO duplica em "Nesta conversa" nem aparece na legenda central
    const listItemsIdle = within(screen.getByTestId('live-voice-transcript-list')).getAllByRole('listitem')
    expect(listItemsIdle).toHaveLength(2)
    expect(screen.queryByTestId('live-voice-user-caption')).toBeNull()

    // Mesmo durante thinking, se userText já está persistido (com diferença de espaço/case), não duplica
    useLiveVoiceSpy.mockReturnValue({
      ...baseController,
      phase: 'thinking',
      userText: 'oi orin, tudo bem?',
    } as unknown as ReturnType<typeof useLiveVoice>)
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          transcriptItems={transcriptItems}
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )
    const listItemsThinking = within(screen.getByTestId('live-voice-transcript-list')).getAllByRole('listitem')
    expect(listItemsThinking).toHaveLength(2)
    expect(screen.getByTestId('live-voice-user-caption').textContent).toContain('oi orin, tudo bem?')
  })

  it('WS-5: captionsEnabled=false mantém live-voice-captions montado com data-captions-enabled="false" e oculto visualmente', () => {
    render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen={true}
          companionName="Orin"
          phaseOverride="listening"
          reducedMotion={true}
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const captions = screen.getByTestId('live-voice-captions')
    const toggle = screen.getByTestId('live-voice-captions-toggle')
    expect(captions.getAttribute('data-captions-enabled')).toBe('true')
    expect(captions.classList.contains('live-stage__captions--hidden')).toBe(false)

    fireEvent.click(toggle)
    expect(captions).toBeTruthy()
    expect(captions.getAttribute('data-captions-enabled')).toBe('false')
    expect(captions.getAttribute('aria-hidden')).toBe('true')
    expect(captions.classList.contains('live-stage__captions--hidden')).toBe(true)
  })

  it('WS-5: GlobalWakeWordListener fecha MicCapture sincronamente ao abrir LiveVoiceStage sem aguardar re-render', async () => {
    window.localStorage.removeItem('orin.live-voice.prefs.v1')
    setLiveVoiceStageOpen(false)

    Object.defineProperty(navigator, 'mediaDevices', {
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [], getAudioTracks: () => [] }),
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
      configurable: true,
      writable: true,
    })

    const closeSpy = vi.fn()
    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic Standby',
      close: closeSpy,
    } as unknown as MicCapture)

    vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue(
      LiveVoiceApi.UNAVAILABLE_CAPABILITIES,
    )

    const fakeClient = {
      request: vi.fn().mockResolvedValue(null),
      createMutationIntent: () => ({ idempotencyKey: 'k-wake-sync-close' }),
    } as unknown as ApiClient

    try {
      render(
        <MemoryRouter initialEntries={['/']}>
          <GlobalWakeWordListener client={fakeClient} />
        </MemoryRouter>,
      )

      await waitFor(() => expect(MicCapture.open).toHaveBeenCalledTimes(1))
      // Emitir abertura do stage diretamente (sem flush/re-render): close deve ser chamado imediatamente
      setLiveVoiceStageOpen(true)
      expect(closeSpy).toHaveBeenCalledTimes(1)
    } finally {
      setLiveVoiceStageOpen(false)
    }
  })
})
