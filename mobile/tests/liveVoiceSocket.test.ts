import { OrinMobileClient } from '../src/api/OrinMobileClient';
import { LiveVoiceSocket, type WebSocketLike } from '../src/api/liveVoiceSocket';

class FakeWebSocket implements WebSocketLike {
  readyState = 1;
  binaryType = 'arraybuffer';
  onopen: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null = null;
  readonly sent: (string | ArrayBuffer | Uint8Array)[] = [];
  readonly url: string;
  closed = false;

  constructor(url: string) {
    this.url = url;
  }

  send(data: string | ArrayBuffer | Uint8Array): void {
    this.sent.push(data);
  }

  close(): void {
    this.closed = true;
    this.readyState = 3;
    this.onclose?.({ code: 1000, reason: 'closed' });
  }

  emitServerJson(payload: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

describe('LiveVoiceSocket protocol', () => {
  it('acquires ws.live_voice ticket, tracks audio_epoch, sends barge_in with "epoch", and handles voice events', async () => {
    let ticketRequestBody: unknown = null;
    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      getTokens: async () => ({
        accessToken: 'acc_voice',
        refreshToken: 'ref_voice',
        accessExpiresAt: '2026-12-10T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
      fetchImpl: async (url: string, init?: RequestInit) => {
        if (url.endsWith('/v1/auth/stream-ticket')) {
          ticketRequestBody = JSON.parse(String(init?.body));
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({
              ticket: 'vtick_987',
              purpose: 'ws.live_voice',
              expires_at: '2026-12-04T22:00:00Z',
            }),
          } as Response;
        }
        throw new Error(`Unexpected fetch: ${url}`);
      },
      nowMs: () => Date.parse('2026-12-04T12:00:00Z'),
    });

    let createdWs: FakeWebSocket | undefined;
    const receivedTranscripts: string[] = [];
    const receivedClearEpochs: number[] = [];
    const receivedTtsChunks: number[] = [];
    const receivedEchoes: string[] = [];
    let eouWaited = false;
    let sttProcessing = false;
    let sttErrored = false;

    const voice = new LiveVoiceSocket({
      client,
      conversationId: 'conv_live_1',
      webSocketFactory: (url) => {
        const ws = new FakeWebSocket(url);
        createdWs = ws;
        return ws;
      },
      handlers: {
        onAudioClear: (ev) => receivedClearEpochs.push(ev.new_epoch),
        onTtsChunk: (ev) => receivedTtsChunks.push(ev.chunk_seq),
        onSttProcessing: () => {
          sttProcessing = true;
        },
        onSttTranscript: (ev) => receivedTranscripts.push(ev.text),
        onSttError: () => {
          sttErrored = true;
        },
        onVadEchoDiscarded: (ev) => receivedEchoes.push(ev.text),
        onVadEouWait: () => {
          eouWaited = true;
        },
      },
    });

    await voice.connect();

    expect(ticketRequestBody).toEqual({ purpose: 'ws.live_voice' });
    if (!createdWs) {
      throw new Error('Expected WebSocket instance to be created');
    }
    const ws = createdWs as FakeWebSocket;
    expect(ws.url).toBe(
      'wss://orin.example.com/v1/conversations/conv_live_1/live?ticket=vtick_987',
    );

    // Server sends session.ready + tts.chunk
    ws.emitServerJson({ type: 'session.ready', audio_epoch: 3 });
    expect(voice.getAudioEpoch()).toBe(3);

    ws.emitServerJson({
      type: 'tts.chunk',
      audio_epoch: 3,
      chunk_seq: 2,
      text: 'Hello there',
    });
    expect(receivedTtsChunks).toEqual([2]);

    // Client reports playback progress and triggers barge-in
    voice.sendPlaybackProgress(2, 420);
    voice.sendBargeIn();

    const parsedSent = ws.sent
      .filter((item): item is string => typeof item === 'string')
      .map((item) => JSON.parse(item));

    expect(parsedSent).toContainEqual({
      type: 'playback_progress',
      chunk_seq: 2,
      played_ms: 420,
    });
    expect(parsedSent).toContainEqual({
      type: 'barge_in',
      epoch: 3,
      chunk_seq: 2,
      played_ms: 420,
    });

    // Server confirms audio.clear with new_epoch = 4
    ws.emitServerJson({
      type: 'audio.clear',
      previous_epoch: 3,
      new_epoch: 4,
      interrupted_chunk_seq: 2,
      played_ms: 420,
      truncated_text: 'Hello',
      unspoken_text: 'there',
      system_receipt: '[interrupted]',
    });
    expect(voice.getAudioEpoch()).toBe(4);
    expect(receivedClearEpochs).toEqual([4]);

    // Client streams binary PCM + audio_speech_end + speak_text
    const pcm = new Uint8Array([1, 2, 3, 4]);
    voice.sendPcmFrame(pcm);
    expect(ws.sent).toContain(pcm);

    voice.sendSpeechEnd({ sampleRate: 16000, silenceMs: 500 });
    voice.sendSpeakText('Checking your calendar');

    // Server sends STT & VAD events
    ws.emitServerJson({ type: 'stt.processing', provider: 'whisper', audio_ms: 850 });
    ws.emitServerJson({ type: 'vad.echo_discarded', text: 'Hello', audio_epoch: 4 });
    ws.emitServerJson({
      type: 'vad.eou_wait',
      is_end_of_utterance: false,
      required_silence_ms: 900,
      silence_ms: 400,
      audio_epoch: 4,
    });
    ws.emitServerJson({
      type: 'stt.transcript',
      text: 'What is on my schedule today?',
      audio_epoch: 4,
      is_end_of_utterance: true,
    });
    ws.emitServerJson({ type: 'stt.error', code: 'timeout', message: 'Timed out' });

    expect(sttProcessing).toBe(true);
    expect(receivedEchoes).toEqual(['Hello']);
    expect(eouWaited).toBe(true);
    expect(receivedTranscripts).toEqual(['What is on my schedule today?']);
    expect(sttErrored).toBe(true);

    voice.disconnect();
    expect(ws.closed).toBe(true);
  });
});
