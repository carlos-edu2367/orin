export type QrParseErrorCode =
  | 'EMPTY_INPUT'
  | 'DANGEROUS_SCHEME'
  | 'EMBEDDED_CREDENTIALS'
  | 'INVALID_URL'
  | 'CLEARTEXT_HTTP_DISALLOWED'
  | 'PUBLIC_HTTP_FORBIDDEN'
  | 'UNSUPPORTED_QR_FORMAT'
  | 'MISSING_REQUIRED_PARAM';

export class QrParseError extends Error {
  readonly code: QrParseErrorCode;

  constructor(code: QrParseErrorCode, message: string) {
    super(message);
    this.name = 'QrParseError';
    this.code = code;
  }
}

export interface UrlParseOptions {
  readonly allowLocalHttp?: boolean;
}

export interface NormalizedServerUrl {
  readonly serverUrl: string;
  readonly host: string;
  readonly isLocalHttp: boolean;
}

export type ParsedQrPayload =
  | {
      readonly kind: 'pair';
      readonly serverUrl: string;
      readonly pairingCode: string;
      readonly isLocalHttp: boolean;
    }
  | {
      readonly kind: 'invite';
      readonly serverUrl: string;
      readonly inviteToken: string;
      readonly isLocalHttp: boolean;
    };

export type ParsedOnboardingLink =
  | ParsedQrPayload
  | {
      readonly kind: 'server';
      readonly serverUrl: string;
      readonly host: string;
      readonly isLocalHttp: boolean;
    };

const DANGEROUS_SCHEME_REGEX = /^(javascript|data|file|content|vbscript|blob|ftp|tel|mailto|sms):/i;
const HAS_SCHEME_REGEX = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\//;

function isPrivateOrLoopbackHost(hostname: string): boolean {
  const lower = hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (lower === 'localhost' || lower === '::1' || lower.endsWith('.local')) {
    return true;
  }
  const ipv4Match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(lower);
  if (!ipv4Match) {
    return false;
  }
  const octets = ipv4Match.slice(1).map((n) => Number.parseInt(n, 10));
  if (octets.some((o) => Number.isNaN(o) || o < 0 || o > 255)) {
    return false;
  }
  const [a, b] = octets;
  if (a === 127) return true;
  if (a === 10) return true;
  if (a === 192 && b === 168) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  return false;
}

function rejectDangerousOrCredentials(raw: string): void {
  const trimmed = raw.trim();
  if (!trimmed) {
    throw new QrParseError('EMPTY_INPUT', 'Server address or QR payload is empty');
  }
  if (DANGEROUS_SCHEME_REGEX.test(trimmed)) {
    throw new QrParseError('DANGEROUS_SCHEME', 'Unsupported or dangerous URL scheme');
  }
}

/**
 * Normalizes a manual server address (`orin.example.com` -> `https://orin.example.com`).
 * Enforces HTTPS by default; permits `http://` ONLY for loopback or RFC1918 LAN addresses
 * when `allowLocalHttp: true` is explicitly opted in.
 */
export function normalizeServerUrl(
  rawInput: string,
  options: UrlParseOptions = {},
): NormalizedServerUrl {
  rejectDangerousOrCredentials(rawInput);
  const trimmed = rawInput.trim();

  // Reject schemes without // such as custom dangerous protocols.
  const colonIdx = trimmed.indexOf(':');
  const slashIdx = trimmed.indexOf('/');
  const hasExplicitScheme = HAS_SCHEME_REGEX.test(trimmed);
  if (!hasExplicitScheme && colonIdx > 0 && (slashIdx === -1 || colonIdx < slashIdx)) {
    // Allow host:port (digits after colon)
    const afterColon = trimmed.slice(colonIdx + 1);
    const isHostPort = /^\d+(?:\/|$)/.test(afterColon);
    if (!isHostPort) {
      throw new QrParseError('DANGEROUS_SCHEME', 'Unsupported URL scheme');
    }
  }

  const candidate = hasExplicitScheme ? trimmed : `https://${trimmed}`;

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new QrParseError('INVALID_URL', 'Invalid server URL');
  }

  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    throw new QrParseError('DANGEROUS_SCHEME', `Scheme "${parsed.protocol}" is not permitted`);
  }

  if (parsed.username || parsed.password) {
    throw new QrParseError('EMBEDDED_CREDENTIALS', 'Embedded credentials in server URL are forbidden');
  }

  if (!parsed.hostname) {
    throw new QrParseError('INVALID_URL', 'Server hostname is required');
  }

  const isHttp = parsed.protocol === 'http:';
  if (isHttp) {
    if (!isPrivateOrLoopbackHost(parsed.hostname)) {
      throw new QrParseError(
        'PUBLIC_HTTP_FORBIDDEN',
        'Cleartext HTTP is strictly forbidden for non-local servers',
      );
    }
    if (!options.allowLocalHttp) {
      throw new QrParseError(
        'CLEARTEXT_HTTP_DISALLOWED',
        'Cleartext local HTTP requires explicit user opt-in',
      );
    }
  }

  // Strip trailing slashes from origin + optional base path (never keep query/hash)
  const cleanPath = parsed.pathname.replace(/\/+$/, '');
  const serverUrl = `${parsed.origin}${cleanPath}`;

  return {
    serverUrl,
    host: parsed.host,
    isLocalHttp: isHttp,
  };
}

/**
 * Parses Orin QR payloads and magic invite links:
 * - `orin://pair?server=...&code=...`
 * - `orin://invite?server=...&token=...`
 * - `https://<host>/invite/<token>` (or local `http://` with explicit `allowLocalHttp: true`)
 */
export function parseQrPayload(
  rawInput: string,
  options: UrlParseOptions = {},
): ParsedQrPayload {
  rejectDangerousOrCredentials(rawInput);
  const trimmed = rawInput.trim();

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new QrParseError('UNSUPPORTED_QR_FORMAT', 'QR payload is not a valid URI');
  }

  if (parsed.username || parsed.password) {
    throw new QrParseError('EMBEDDED_CREDENTIALS', 'Embedded credentials in QR URI are forbidden');
  }

  if (parsed.protocol === 'orin:') {
    const action = (parsed.hostname || parsed.pathname.replace(/^\/+/, '')).toLowerCase();
    const rawServer = (parsed.searchParams.get('server') ?? '').trim();
    if (!rawServer) {
      throw new QrParseError('MISSING_REQUIRED_PARAM', 'Missing server parameter in orin:// URI');
    }
    const normalizedServer = normalizeServerUrl(rawServer, options);

    if (action === 'pair') {
      const pairingCode = (parsed.searchParams.get('code') ?? '').trim();
      if (!pairingCode) {
        throw new QrParseError('MISSING_REQUIRED_PARAM', 'Missing pairing code in orin://pair URI');
      }
      return {
        kind: 'pair',
        serverUrl: normalizedServer.serverUrl,
        pairingCode,
        isLocalHttp: normalizedServer.isLocalHttp,
      };
    }

    if (action === 'invite') {
      const inviteToken = (parsed.searchParams.get('token') ?? '').trim();
      if (!inviteToken) {
        throw new QrParseError('MISSING_REQUIRED_PARAM', 'Missing invite token in orin://invite URI');
      }
      return {
        kind: 'invite',
        serverUrl: normalizedServer.serverUrl,
        inviteToken,
        isLocalHttp: normalizedServer.isLocalHttp,
      };
    }

    throw new QrParseError('UNSUPPORTED_QR_FORMAT', `Unsupported orin:// action "${action}"`);
  }

  if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
    const inviteMatch = /^\/invite\/([^/?#]+)\/?$/.exec(parsed.pathname);
    if (inviteMatch) {
      const inviteToken = decodeURIComponent(inviteMatch[1]).trim();
      if (!inviteToken) {
        throw new QrParseError('MISSING_REQUIRED_PARAM', 'Invite token cannot be empty');
      }
      const normalizedServer = normalizeServerUrl(parsed.origin, options);
      return {
        kind: 'invite',
        serverUrl: normalizedServer.serverUrl,
        inviteToken,
        isLocalHttp: normalizedServer.isLocalHttp,
      };
    }

    const pairMatch = /^\/pair\/?$/.exec(parsed.pathname);
    if (pairMatch) {
      const pairingCode = (parsed.searchParams.get('code') ?? '').trim();
      if (!pairingCode) {
        throw new QrParseError('MISSING_REQUIRED_PARAM', 'Missing pairing code in /pair link');
      }
      const rawServer = (parsed.searchParams.get('server') ?? '').trim();
      const normalizedServer = normalizeServerUrl(rawServer || parsed.origin, options);
      return {
        kind: 'pair',
        serverUrl: normalizedServer.serverUrl,
        pairingCode,
        isLocalHttp: normalizedServer.isLocalHttp,
      };
    }

    throw new QrParseError(
      'UNSUPPORTED_QR_FORMAT',
      'HTTP(S) QR link must match /invite/<token> or /pair?code=<code>',
    );
  }

  throw new QrParseError('DANGEROUS_SCHEME', `Unsupported scheme "${parsed.protocol}"`);
}

/**
 * Parses any onboarding link pasted or scanned by the user:
 * - `orin://pair?server=...&code=...`
 * - `orin://invite?server=...&token=...`
 * - `https://<host>/invite/<token>` or `https://<host>/pair?code=...`
 * - Direct server / Cloudflare tunnel URLs such as `https://xxx.trycloudflare.com`
 *   or bare hostnames (`orin.example.com`), which route into manual login prefilled.
 */
export function parseOnboardingLink(
  rawInput: string,
  options: UrlParseOptions = {},
): ParsedOnboardingLink {
  rejectDangerousOrCredentials(rawInput);
  const trimmed = rawInput.trim();

  try {
    return parseQrPayload(trimmed, options);
  } catch (err) {
    if (!(err instanceof QrParseError) || err.code !== 'UNSUPPORTED_QR_FORMAT') {
      throw err;
    }
    // If it was an invalid `orin://` action, do not treat it as a hostname.
    if (/^orin:/i.test(trimmed)) {
      throw err;
    }
  }

  const normalized = normalizeServerUrl(trimmed, options);
  return {
    kind: 'server',
    serverUrl: normalized.serverUrl,
    host: normalized.host,
    isLocalHttp: normalized.isLocalHttp,
  };
}
