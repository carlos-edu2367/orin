import {
  normalizeServerUrl,
  parseOnboardingLink,
  parseQrPayload,
  QrParseError,
} from '../src/api/qrParser';

describe('qrParser & normalizeServerUrl', () => {
  it('parses orin://pair URIs over HTTPS', () => {
    const parsed = parseQrPayload(
      'orin://pair?server=https%3A%2F%2Forin.example.com%2F&code=AB12CD',
    );
    expect(parsed).toEqual({
      kind: 'pair',
      serverUrl: 'https://orin.example.com',
      pairingCode: 'AB12CD',
      isLocalHttp: false,
    });
  });

  it('parses orin://invite URIs', () => {
    const parsed = parseQrPayload(
      'orin://invite?server=https%3A%2F%2Fhome.orin.dev&token=inv_magic_987',
    );
    expect(parsed).toEqual({
      kind: 'invite',
      serverUrl: 'https://home.orin.dev',
      inviteToken: 'inv_magic_987',
      isLocalHttp: false,
    });
  });

  it('parses https://<host>/invite/<token> magic links', () => {
    const parsed = parseQrPayload('https://team.orin.dev/invite/tok_abc_123/');
    expect(parsed).toEqual({
      kind: 'invite',
      serverUrl: 'https://team.orin.dev',
      inviteToken: 'tok_abc_123',
      isLocalHttp: false,
    });
  });

  it('normalizes manual domain input to HTTPS without trailing slash', () => {
    expect(normalizeServerUrl('orin.example.com')).toEqual({
      serverUrl: 'https://orin.example.com',
      host: 'orin.example.com',
      isLocalHttp: false,
    });
    expect(normalizeServerUrl('https://orin.example.com:8443/app///')).toEqual({
      serverUrl: 'https://orin.example.com:8443/app',
      host: 'orin.example.com:8443',
      isLocalHttp: false,
    });
  });

  it('rejects dangerous schemes and embedded credentials', () => {
    for (const bad of [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'data:text/html,<script>alert(1)</script>',
      'content://media/external/file/1',
    ]) {
      expect(() => normalizeServerUrl(bad)).toThrow(QrParseError);
      expect(() => parseQrPayload(bad)).toThrow(QrParseError);
    }

    expect(() => normalizeServerUrl('https://alice:secret@orin.example.com')).toThrow(
      expect.objectContaining({ code: 'EMBEDDED_CREDENTIALS' }),
    );
    expect(() =>
      parseQrPayload('orin://pair?server=https://user:pass@orin.example.com&code=123456'),
    ).toThrow(expect.objectContaining({ code: 'EMBEDDED_CREDENTIALS' }));
  });

  it('blocks cleartext HTTP by default and only allows RFC1918/loopback with explicit opt-in', () => {
    // Public HTTP is always forbidden even with allowLocalHttp: true
    expect(() => normalizeServerUrl('http://orin.example.com')).toThrow(
      expect.objectContaining({ code: 'PUBLIC_HTTP_FORBIDDEN' }),
    );
    expect(() =>
      normalizeServerUrl('http://orin.example.com', { allowLocalHttp: true }),
    ).toThrow(expect.objectContaining({ code: 'PUBLIC_HTTP_FORBIDDEN' }));

    // Private LAN / loopback HTTP blocked without opt-in
    expect(() => normalizeServerUrl('http://192.168.1.42:8000')).toThrow(
      expect.objectContaining({ code: 'CLEARTEXT_HTTP_DISALLOWED' }),
    );
    expect(() => normalizeServerUrl('http://localhost:8000')).toThrow(
      expect.objectContaining({ code: 'CLEARTEXT_HTTP_DISALLOWED' }),
    );

    // Allowed when explicitly opted in
    expect(
      normalizeServerUrl('http://192.168.1.42:8000/', { allowLocalHttp: true }),
    ).toEqual({
      serverUrl: 'http://192.168.1.42:8000',
      host: '192.168.1.42:8000',
      isLocalHttp: true,
    });

    expect(
      parseQrPayload('orin://pair?server=http%3A%2F%2F10.0.0.5%3A8080&code=LAN999', {
        allowLocalHttp: true,
      }),
    ).toEqual({
      kind: 'pair',
      serverUrl: 'http://10.0.0.5:8080',
      pairingCode: 'LAN999',
      isLocalHttp: true,
    });
  });

  it('accepts Cloudflare tunnel URLs and server addresses in parseOnboardingLink', () => {
    expect(
      parseOnboardingLink('https://bright-river-functions.trycloudflare.com/'),
    ).toEqual({
      kind: 'server',
      serverUrl: 'https://bright-river-functions.trycloudflare.com',
      host: 'bright-river-functions.trycloudflare.com',
      isLocalHttp: false,
    });

    expect(
      parseOnboardingLink('orin://pair?server=https://bright-river-functions.trycloudflare.com&code=PAIR42'),
    ).toEqual({
      kind: 'pair',
      serverUrl: 'https://bright-river-functions.trycloudflare.com',
      pairingCode: 'PAIR42',
      isLocalHttp: false,
    });

    expect(
      parseOnboardingLink('https://bright-river-functions.trycloudflare.com/pair?code=PAIR99'),
    ).toEqual({
      kind: 'pair',
      serverUrl: 'https://bright-river-functions.trycloudflare.com',
      pairingCode: 'PAIR99',
      isLocalHttp: false,
    });

    // Still rejects invalid orin:// actions and dangerous schemes
    expect(() => parseOnboardingLink('orin://unknown?server=https://orin.dev')).toThrow(
      expect.objectContaining({ code: 'UNSUPPORTED_QR_FORMAT' }),
    );
    expect(() => parseOnboardingLink('javascript:alert(1)')).toThrow(QrParseError);
    expect(() => parseOnboardingLink('http://192.168.1.42:49210')).toThrow(
      expect.objectContaining({ code: 'CLEARTEXT_HTTP_DISALLOWED' }),
    );
    expect(
      parseOnboardingLink('http://192.168.1.42:49210', { allowLocalHttp: true }),
    ).toEqual({
      kind: 'server',
      serverUrl: 'http://192.168.1.42:49210',
      host: '192.168.1.42:49210',
      isLocalHttp: true,
    });
  });

  it('normalizes schemeless tunnel domains, http://*.trycloudflare.com, schemeless /pair & /invite, and pasted punctuation', () => {
    // Bare trycloudflare domain without https://
    expect(
      parseOnboardingLink('together-geometry-recognised-webster.trycloudflare.com'),
    ).toEqual({
      kind: 'server',
      serverUrl: 'https://together-geometry-recognised-webster.trycloudflare.com',
      host: 'together-geometry-recognised-webster.trycloudflare.com',
      isLocalHttp: false,
    });

    // Accidental http:// on trycloudflare upgrades safely to https://
    expect(
      normalizeServerUrl('http://together-geometry-recognised-webster.trycloudflare.com/'),
    ).toEqual({
      serverUrl: 'https://together-geometry-recognised-webster.trycloudflare.com',
      host: 'together-geometry-recognised-webster.trycloudflare.com',
      isLocalHttp: false,
    });

    // Schemeless /pair and /invite links
    expect(
      parseOnboardingLink('my-tunnel.trycloudflare.com/pair?code=XYZ789'),
    ).toEqual({
      kind: 'pair',
      serverUrl: 'https://my-tunnel.trycloudflare.com',
      pairingCode: 'XYZ789',
      isLocalHttp: false,
    });

    expect(
      parseOnboardingLink('my-tunnel.trycloudflare.com/invite/inv_token_42'),
    ).toEqual({
      kind: 'invite',
      serverUrl: 'https://my-tunnel.trycloudflare.com',
      inviteToken: 'inv_token_42',
      isLocalHttp: false,
    });

    // Invisible chars, trailing dot, surrounding quotes/whitespace from chat copy-paste
    expect(
      normalizeServerUrl('  \u200B"https://my-tunnel.trycloudflare.com."\n'),
    ).toEqual({
      serverUrl: 'https://my-tunnel.trycloudflare.com',
      host: 'my-tunnel.trycloudflare.com',
      isLocalHttp: false,
    });
  });
});
