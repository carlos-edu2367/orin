import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { evaluateUpdateAvailability } from '../src/api/apkUpdater';
import { parseOnboardingLink, parseQrPayload } from '../src/api/qrParser';
import { streamSseOverXhr, type SseFrame } from '../src/api/mobileStreamClient';
import { MarkdownText, parseInlineTokens, parseMarkdownBlocks } from '../src/components/MarkdownText';
import { PulseAvatarSkia } from '../src/components/PulseAvatarSkia';
import { I18nProvider } from '../src/i18n';
import { formatChatTimestampDivider } from '../src/screens/PulseChatScreen';
import { ThemeProvider } from '../src/theme/ThemeContext';
import { buildQueryString, parseUrlParts, parseUtcAwareDate } from '../src/utils/url';
import {
  applyOrinAndroidManifest,
  applyTransparentAdaptiveIconXml,
} from '../plugins/withOrinAndroidRelease';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const fs = require('fs') as { readFileSync(p: string, enc: string): string };
// eslint-disable-next-line @typescript-eslint/no-require-imports
const path = require('path') as { join(...parts: string[]): string; resolve(...parts: string[]): string };
// eslint-disable-next-line @typescript-eslint/no-require-imports
const TestRenderer = require('react-test-renderer') as {
  create(el: React.ReactElement): {
    root: {
      find(pred: (n: any) => boolean): any;
      findAll(pred: (n: any) => boolean): any[];
    };
    unmount(): void;
  };
  act(cb: () => void | Promise<void>): Promise<void> | void;
};

describe('Mobile v1.0.4 fixes (Hermes URL/QR/Updater, SSE XHR, UTC->local, Markdown, Icon, Avatar)', () => {
  it('parses orin://pair QR and HTTPS APK URLs even when global URL/URLSearchParams throw not implemented (Hermes Android)', () => {
    const g = globalThis as unknown as { URL: unknown; URLSearchParams: unknown };
    const originalUrl = g.URL;
    const originalParams = g.URLSearchParams;

    // Simulate React Native 0.76 Hermes stubbed URL / URLSearchParams
    class StubRnUrl {
      get protocol(): string {
        throw new Error('URL.protocol is not implemented');
      }
      get hostname(): string {
        throw new Error('URL.hostname is not implemented');
      }
      get searchParams(): unknown {
        return {
          get() {
            throw new Error('URLSearchParams.get is not implemented');
          },
          set() {
            throw new Error('URLSearchParams.set is not implemented');
          },
        };
      }
    }

    (globalThis as unknown as { URL: unknown }).URL = StubRnUrl;
    (globalThis as unknown as { URLSearchParams: unknown }).URLSearchParams = StubRnUrl;
    try {
      const qr = parseQrPayload(
        'orin://pair?server=https%3A%2F%2Fmy-tunnel.trycloudflare.com&code=secret_pair_123',
      );
      expect(qr).toEqual({
        kind: 'pair',
        serverUrl: 'https://my-tunnel.trycloudflare.com',
        pairingCode: 'secret_pair_123',
        isLocalHttp: false,
      });

      const onboarding = parseOnboardingLink('https://my-tunnel.trycloudflare.com/pair?code=abc_999');
      expect(onboarding.kind).toBe('pair');

      const evaluation = evaluateUpdateAvailability('1.0.3', {
        server_version: '1.0.4',
        server_id_hash: 'srv_test_hash',
        min_apk_version: '1.0.0',
        latest_apk_version: '1.0.4',
        apk_download_url:
          'https://github.com/carlos-edu2367/orin/releases/download/v1.0.4/orin-pulse-v1.0.4-universal.apk',
        sha256: 'a'.repeat(64),
        supported_push_modes: ['direct_sse'],
      });
      expect(evaluation.updateAvailable).toBe(true);
      expect(evaluation.blockedReason).toBeNull();

      expect(buildQueryString({ after: '42', limit: 30, empty: '' })).toBe('after=42&limit=30');
      expect(parseUrlParts('https://orin.example.com:443/v1?x=1')?.origin).toBe(
        'https://orin.example.com',
      );
    } finally {
      (globalThis as unknown as { URL: unknown }).URL = originalUrl;
      (globalThis as unknown as { URLSearchParams: unknown }).URLSearchParams = originalParams;
    }
  });

  it('interprets naive SQLite UTC timestamps as UTC and formats them in local device time', () => {
    const naive = parseUtcAwareDate('2026-12-06T05:17:00');
    const explicit = parseUtcAwareDate('2026-12-06T05:17:00Z');
    expect(naive).not.toBeNull();
    expect(explicit).not.toBeNull();
    expect(naive!.getTime()).toBe(explicit!.getTime());

    const spaceSep = parseUtcAwareDate('2026-12-06 05:17:00');
    expect(spaceSep!.getTime()).toBe(explicit!.getTime());

    // Verify formatChatTimestampDivider uses local Date hours/minutes of that UTC instant
    const expectedHours = String(explicit!.getHours()).padStart(2, '0');
    const expectedMinutes = String(explicit!.getMinutes()).padStart(2, '0');
    const label = formatChatTimestampDivider(
      '2026-12-06T05:17:00',
      'pt-BR',
      (k) => (k === 'chat.today' ? 'Hoje' : k),
      explicit!,
    );
    expect(label).toBe(`Hoje ${expectedHours}:${expectedMinutes}`);
  });

  it('streams SSE frames progressively via XMLHttpRequest and closes immediately when terminal frame arrives', async () => {
    const originalXhr = (globalThis as unknown as { XMLHttpRequest?: unknown }).XMLHttpRequest;
    let aborted = false;

    class MockProgressiveXhr {
      readyState = 0;
      status = 0;
      responseText = '';
      onreadystatechange: (() => void) | null = null;
      onprogress: (() => void) | null = null;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;

      open() {
        this.readyState = 1;
      }
      setRequestHeader() {
        // noop
      }
      abort() {
        aborted = true;
        this.onabort?.();
      }
      send() {
        setTimeout(() => {
          this.status = 200;
          this.readyState = 2;
          this.onreadystatechange?.();

          this.readyState = 3;
          this.responseText =
            'event: assistant.delta\ndata: {"delta":"Olá "}\n\n';
          this.onprogress?.();

          this.responseText +=
            'event: assistant.completed\ndata: {"content":"Olá Carlos!"}\n\n';
          this.onprogress?.();
        }, 0);
      }
    }

    (globalThis as unknown as { XMLHttpRequest: unknown }).XMLHttpRequest = MockProgressiveXhr;
    try {
      const frames: SseFrame[] = [];
      let opened = false;
      await streamSseOverXhr({
        url: 'https://orin.example.com/v1/conversations/c1/events',
        onOpen: () => {
          opened = true;
        },
        onFrame: (frame) => {
          frames.push(frame);
          return frame.event === 'assistant.completed';
        },
      });
      expect(opened).toBe(true);
      expect(frames.map((f) => f.event)).toEqual(['assistant.delta', 'assistant.completed']);
      expect(aborted).toBe(true);
    } finally {
      (globalThis as unknown as { XMLHttpRequest?: unknown }).XMLHttpRequest = originalXhr;
    }
  });

  it('parses and renders Markdown (headings, code blocks, lists, quotes, tables, inline formatting)', () => {
    const sample = [
      '# Resumo',
      'Texto com **negrito**, *itálico*, `inline` e [link](https://orin.dev).',
      '> Nota importante',
      '- Item 1',
      '- Item 2',
      '```ts',
      'const x = 1;',
      '```',
      '| Col A | Col B |',
      '| --- | --- |',
      '| 1 | 2 |',
    ].join('\n');

    const blocks = parseMarkdownBlocks(sample);
    expect(blocks.map((b) => b.kind)).toEqual([
      'heading',
      'paragraph',
      'blockquote',
      'list',
      'code',
      'table',
    ]);
    expect(parseInlineTokens('**oi** `code`').map((t) => t.kind)).toEqual([
      'bold',
      'text',
      'code',
    ]);

    const queryClient = new QueryClient();
    let renderer!: ReturnType<typeof TestRenderer.create>;
    TestRenderer.act(() => {
      renderer = TestRenderer.create(
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="pt-BR">
            <ThemeProvider initialMode="dark">
              <MarkdownText content={sample} />
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>,
      );
    });
    expect(
      renderer.root.findAll((n) => typeof n.type === 'string' && n.props?.testID === 'markdown-code-block'),
    ).toHaveLength(1);
    expect(
      renderer.root.findAll((n) => typeof n.type === 'string' && n.props?.testID === 'markdown-heading-1'),
    ).toHaveLength(1);
    expect(
      renderer.root.findAll((n) => typeof n.type === 'string' && n.props?.testID === 'markdown-blockquote'),
    ).toHaveLength(1);
    renderer.unmount();
  });

  it('configures transparent Android adaptive icon background and REQUEST_INSTALL_PACKAGES permission', () => {
    const appJson = JSON.parse(
      fs.readFileSync(path.join(path.resolve(process.cwd()), 'app.json'), 'utf8'),
    );
    expect(appJson.expo.android.adaptiveIcon.backgroundColor).toBe('#00000000');
    expect(appJson.expo.android.permissions).toContain('REQUEST_INSTALL_PACKAGES');

    const xml =
      '<adaptive-icon><background android:drawable="@color/iconBackground"/><foreground android:drawable="@mipmap/ic_launcher_foreground"/></adaptive-icon>';
    expect(applyTransparentAdaptiveIconXml(xml)).toContain(
      '<background android:drawable="@android:color/transparent"/>',
    );

    const manifest = applyOrinAndroidManifest({ manifest: { application: [{ $: {} }] } });
    const perms = (
      manifest.manifest as unknown as {
        'uses-permission': Array<{ $: { 'android:name': string } }>;
      }
    )['uses-permission'];
    expect(perms.some((p) => p.$['android:name'] === 'android.permission.REQUEST_INSTALL_PACKAGES')).toBe(
      true,
    );
  });

  it('renders PulseAvatarSkia without an outer halo/status ring circle in idle state', () => {
    let renderer!: ReturnType<typeof TestRenderer.create>;
    TestRenderer.act(() => {
      renderer = TestRenderer.create(
        <PulseAvatarSkia family="orb" preset="aura" state="idle" size={56} />,
      );
    });
    // No outer ring stroke Circle with r >= 50
    const largeCircles = renderer.root.findAll(
      (n) => n.type === 'SkiaCircle' && typeof n.props?.r === 'number' && n.props.r >= 50,
    );
    expect(largeCircles).toHaveLength(0);
    renderer.unmount();
  });
});
