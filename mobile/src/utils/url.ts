export interface ParsedUrlParts {
  readonly protocol: string;
  readonly username: string;
  readonly password: string;
  readonly hostname: string;
  readonly port: string;
  readonly host: string;
  readonly origin: string;
  readonly pathname: string;
  readonly search: string;
  readonly hash: string;
  readonly searchParams: Readonly<Record<string, string>>;
}

function safeDecodeComponent(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/**
 * Pure query-string parser that never depends on React Native's incomplete
 * `URLSearchParams.get()` implementation (which throws `not implemented` on Hermes/Android).
 */
export function parseQueryString(search: string): Record<string, string> {
  const out: Record<string, string> = {};
  const trimmed = search.startsWith('?') ? search.slice(1) : search;
  if (!trimmed) return out;
  for (const pair of trimmed.split('&')) {
    if (!pair) continue;
    const eqIdx = pair.indexOf('=');
    const rawKey = eqIdx === -1 ? pair : pair.slice(0, eqIdx);
    const rawVal = eqIdx === -1 ? '' : pair.slice(eqIdx + 1);
    const key = safeDecodeComponent(rawKey.replace(/\+/g, ' '));
    const val = safeDecodeComponent(rawVal.replace(/\+/g, ' '));
    if (key && !(key in out)) {
      out[key] = val;
    }
  }
  return out;
}

/**
 * Pure query-string builder safe on React Native / Hermes (avoids `URLSearchParams.set`).
 */
export function buildQueryString(
  params: Readonly<Record<string, string | number | boolean | null | undefined>>,
): string {
  const parts: string[] = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }
  return parts.join('&');
}

/**
 * Pure RFC 3986 URI parser safe across Hermes / Android / iOS / Node without
 * depending on React Native's stubbed `URL` getters (`protocol`, `hostname`, `searchParams`, etc.).
 */
export function parseUrlParts(raw: string): ParsedUrlParts | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;

  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/(.*)$/.exec(trimmed);
  if (!schemeMatch) {
    return null;
  }

  const protocol = `${schemeMatch[1].toLowerCase()}:`;
  let rest = schemeMatch[2];

  let hash = '';
  const hashIdx = rest.indexOf('#');
  if (hashIdx !== -1) {
    hash = rest.slice(hashIdx);
    rest = rest.slice(0, hashIdx);
  }

  let search = '';
  const queryIdx = rest.indexOf('?');
  if (queryIdx !== -1) {
    search = rest.slice(queryIdx);
    rest = rest.slice(0, queryIdx);
  }

  let authority = rest;
  let pathname = '/';
  const slashIdx = rest.indexOf('/');
  if (slashIdx !== -1) {
    authority = rest.slice(0, slashIdx);
    pathname = rest.slice(slashIdx) || '/';
  }

  // Reject whitespace or control chars inside authority
  for (let i = 0; i < authority.length; i += 1) {
    const code = authority.charCodeAt(i);
    if (code <= 0x20 || code === 0x7f) {
      return null;
    }
  }

  let username = '';
  let password = '';
  let hostPort = authority;
  const atIdx = authority.lastIndexOf('@');
  if (atIdx !== -1) {
    const userInfo = authority.slice(0, atIdx);
    hostPort = authority.slice(atIdx + 1);
    const colonIdx = userInfo.indexOf(':');
    if (colonIdx !== -1) {
      username = userInfo.slice(0, colonIdx);
      password = userInfo.slice(colonIdx + 1);
    } else {
      username = userInfo;
    }
  }

  let hostname = '';
  let port = '';
  if (hostPort.startsWith('[')) {
    const closeBracket = hostPort.indexOf(']');
    if (closeBracket === -1) return null;
    hostname = hostPort.slice(0, closeBracket + 1).toLowerCase();
    const afterBracket = hostPort.slice(closeBracket + 1);
    if (afterBracket) {
      if (!afterBracket.startsWith(':')) return null;
      port = afterBracket.slice(1);
    }
  } else {
    const colonIdx = hostPort.lastIndexOf(':');
    if (colonIdx !== -1) {
      hostname = hostPort.slice(0, colonIdx).toLowerCase();
      port = hostPort.slice(colonIdx + 1);
    } else {
      hostname = hostPort.toLowerCase();
    }
  }

  if (port) {
    if (!/^\d+$/.test(port)) return null;
    const portNum = Number.parseInt(port, 10);
    if (portNum < 1 || portNum > 65535) return null;
  }

  // Normalize default ports for http/https to match WHATWG URL origin behavior.
  const effectivePort =
    (protocol === 'https:' && port === '443') || (protocol === 'http:' && port === '80')
      ? ''
      : port;
  const host = effectivePort ? `${hostname}:${effectivePort}` : hostname;
  const origin =
    (protocol === 'https:' || protocol === 'http:') && host ? `${protocol}//${host}` : '';

  return {
    protocol,
    username,
    password,
    hostname,
    port: effectivePort,
    host,
    origin,
    pathname,
    search,
    hash,
    searchParams: parseQueryString(search),
  };
}

const HAS_TIMEZONE_SUFFIX_RE = /(?:[zZ]|[+-]\d{2}:?\d{2})$/;
const ISO_DATETIME_NAIVE_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

/**
 * Parses an ISO-8601 timestamp into a local `Date`.
 * SQLite and legacy payloads may omit the trailing `Z`/`+00:00` on UTC timestamps;
 * without normalization JavaScript interprets them as local time (+3h shift in BRT).
 */
export function parseUtcAwareDate(iso: string | null | undefined): Date | null {
  if (!iso || typeof iso !== 'string') return null;
  const trimmed = iso.trim();
  if (!trimmed) return null;

  let normalized = trimmed;
  if (ISO_DATETIME_NAIVE_RE.test(trimmed) && !HAS_TIMEZONE_SUFFIX_RE.test(trimmed)) {
    normalized = `${trimmed.replace(' ', 'T')}Z`;
  }

  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed;
}
