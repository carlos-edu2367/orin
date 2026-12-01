const SENSITIVE_KEY_SEGMENTS = new Set([
  'token',
  'secret',
  'password',
  'passwd',
  'pwd',
  'apikey',
  'auth',
  'authorization',
  'cookie',
  'credential',
  'pat',
  'passphrase',
])

export function splitKeySegments(key: string): string[] {
  return key
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
    .toLowerCase()
    .split(/[_\-.]+/)
    .filter(Boolean)
}

export function isSensitiveKeyName(key: string): boolean {
  const segments = splitKeySegments(key)
  if (segments.length === 0) return false
  for (const segment of segments) {
    if (SENSITIVE_KEY_SEGMENTS.has(segment)) return true
  }
  if (segments.length > 1 && segments[segments.length - 1] === 'key') {
    return true
  }
  for (let i = 0; i < segments.length - 1; i += 1) {
    const a = segments[i]
    const b = segments[i + 1]
    if (
      (a === 'api' && b === 'key') ||
      (a === 'access' && b === 'key') ||
      (a === 'secret' && b === 'access')
    ) {
      return true
    }
  }
  return false
}

const PEM_COMPLETE_RE =
  /-----BEGIN [A-Z0-9 ]+-----[\s\S]*?-----END [A-Z0-9 ]+-----/g
const PEM_TRUNCATED_RE =
  /-----BEGIN [A-Z0-9 ]+-----[\s\S]*$/g

const JWT_RE = /\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{6,}\b/g

const URL_USERPASS_RE = /([a-z][a-z0-9+.-]*:\/\/)([^/\s@:]+):([^/\s@]+)@/gi

const COOKIE_HEADER_RE = /(?<!["'])\b((?:set-)?cookie\s*:\s*)(?!["'])([^\r\n]+)/gi
const COOKIE_PAIR_RE = /([^;=\r\n]+=)([^;\r\n]*)/g

const BEARER_OR_BASIC_TOKEN_RE =
  /\b(bearer|basic)(\s+)([A-Za-z0-9._~+/=-]{16,})(?=$|[\s,;'"`)\]}])/gi

const KNOWN_TOKEN_PREFIX_RE =
  /\b(?:github_pat_[A-Za-z0-9_]{16,}|ghp_[A-Za-z0-9_]{16,}|gho_[A-Za-z0-9_]{16,}|sk_live_[A-Za-z0-9]{16,}|sk_test_[A-Za-z0-9]{16,}|rk_live_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9._-]{16,}|xox[a-z]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|ya29\.[A-Za-z0-9._-]{16,}|glpat-[A-Za-z0-9_-]{16,}|dckr_pat_[A-Za-z0-9_-]{16,}|npm_[A-Za-z0-9]{16,})\b/g

const COLON_QUOTED_PAIR_RE =
  /(?:(["'])([A-Za-z_][A-Za-z0-9_.-]*)\1|\b([A-Za-z_][A-Za-z0-9_.-]*))(\s*:\s*)(["'])([^"'\\\r\n]*(?:\\.[^"'\\\r\n]*)*)\5/g

const EQ_QUOTED_PAIR_RE =
  /\b([A-Za-z_][A-Za-z0-9_.-]*)(\s*=\s*)(["'])([^"'\\\r\n]*(?:\\.[^"'\\\r\n]*)*)\3/g

const EQ_UNQUOTED_PAIR_RE =
  /([?&]|\b)([A-Za-z_][A-Za-z0-9_.-]*)(=)(?!\[redacted\])([^&\s'"`,;)}\]]+)/g

const COLON_UNQUOTED_PAIR_RE =
  /\b([A-Za-z_][A-Za-z0-9_.-]*)(\s*:\s*)(?!\[redacted\])(?![{"'\s])([^\s,;'"`}\]]+)(?=\s*(?:$|[\r\n,;}\]]))/g

// Home directory patterns:
// - POSIX (/home/x, /Users/x, /@fs/home/x, file:///home/x): single segment without spaces.
// - Windows (X:\Users\x, X:/Users/x, JSON X:\\Users\\x, /@fs/X:/Users/x, file:///X:/Users/x):
//   segment may contain spaces (max 64 chars, no trailing space before separator) ONLY when
//   immediately followed by \ or / (or \\ in JSON); otherwise falls back to a single non-space segment.
const VITE_FS_WIN_HOME_RE =
  /(\/@fs)\/[A-Za-z]:\/Users\/(?:(?=[A-Za-z0-9._\-\u00C0-\u024F ]{1,64}\/)[A-Za-z0-9._\-\u00C0-\u024F]+(?: [A-Za-z0-9._\-\u00C0-\u024F]+){1,2}(?=\/)|[^\\/\s'")\]:]{1,64})(?=\/)/gi
const VITE_FS_UNIX_HOME_RE = /(\/@fs)\/(?:Users|home)\/[^\\/\s'")\]:]+(?=\/)/g
const FILE_URI_WIN_HOME_RE =
  /file:\/\/\/[A-Za-z]:\/Users\/(?:(?=[A-Za-z0-9._\-\u00C0-\u024F ]{1,64}\/)[A-Za-z0-9._\-\u00C0-\u024F]+(?: [A-Za-z0-9._\-\u00C0-\u024F]+){1,2}(?=\/)|[^\\/\s'")\]:]{1,64})/gi
const FILE_URI_UNIX_HOME_RE =
  /file:\/\/\/(?:Users|home)\/[^\\/\s'")\]:]+/g
const JSON_WIN_HOME_RE =
  /[A-Za-z]:\\\\Users\\\\(?:(?=[A-Za-z0-9._\-\u00C0-\u024F ]{1,64}\\\\)[A-Za-z0-9._\-\u00C0-\u024F]+(?: [A-Za-z0-9._\-\u00C0-\u024F]+){1,2}(?=\\\\)|[^\\/\s'")\]:]{1,64})/gi
const WIN_BACKSLASH_HOME_RE =
  /[A-Za-z]:\\Users\\(?:(?=[A-Za-z0-9._\-\u00C0-\u024F ]{1,64}\\)[A-Za-z0-9._\-\u00C0-\u024F]+(?: [A-Za-z0-9._\-\u00C0-\u024F]+){1,2}(?=\\)|[^\\/\s'")\]:]{1,64})/gi
const WIN_SLASH_HOME_RE =
  /[A-Za-z]:\/Users\/(?:(?=[A-Za-z0-9._\-\u00C0-\u024F ]{1,64}\/)[A-Za-z0-9._\-\u00C0-\u024F]+(?: [A-Za-z0-9._\-\u00C0-\u024F]+){1,2}(?=\/)|[^\\/\s'")\]:]{1,64})/gi
const UNIX_HOME_RE =
  /(^|[\s("'`,:=])\/(?:Users|home)\/[^\\/\s'")\]:]+/g

/**
 * Redacts credentials, tokens, secrets, PEM blocks, JWTs, URL userinfo with password,
 * Cookie/Set-Cookie values, and OS user home directory paths from diagnostic text
 * before display or copy, without corrupting ordinary error messages.
 */
export function redactDiagnosticText(raw: string): string {
  return raw
    .replace(PEM_COMPLETE_RE, '[redacted]')
    .replace(PEM_TRUNCATED_RE, '[redacted]')
    .replace(JWT_RE, '[redacted]')
    .replace(URL_USERPASS_RE, '$1[redacted]:[redacted]@')
    .replace(COOKIE_HEADER_RE, (_match, prefix: string, value: string) => {
      const redacted = value.replace(COOKIE_PAIR_RE, '$1[redacted]')
      return `${prefix}${redacted}`
    })
    .replace(
      BEARER_OR_BASIC_TOKEN_RE,
      (match, scheme: string, ws: string, token: string) => {
        if (/^[a-z]+$/.test(token)) return match
        if (scheme.toLowerCase() === 'basic' && !/^[A-Za-z0-9+/=_-]{16,}$/.test(token)) {
          return match
        }
        return `${scheme}${ws}[redacted]`
      },
    )
    .replace(KNOWN_TOKEN_PREFIX_RE, '[redacted]')
    .replace(
      COLON_QUOTED_PAIR_RE,
      (
        match,
        keyQuote: string | undefined,
        quotedKey: string | undefined,
        bareKey: string | undefined,
        sep: string,
        valQuote: string,
        value: string,
      ) => {
        const key = quotedKey ?? bareKey ?? ''
        if (!isSensitiveKeyName(key)) return match
        if (!value || /\s/.test(value)) return match
        const keyPart = keyQuote ? `${keyQuote}${key}${keyQuote}` : key
        return `${keyPart}${sep}${valQuote}[redacted]${valQuote}`
      },
    )
    .replace(
      EQ_QUOTED_PAIR_RE,
      (match, key: string, sep: string, quote: string, value: string) => {
        if (!isSensitiveKeyName(key)) return match
        if (!value || /\s/.test(value)) return match
        return `${key}${sep}${quote}[redacted]${quote}`
      },
    )
    .replace(
      EQ_UNQUOTED_PAIR_RE,
      (match, lead: string, key: string, eq: string) => {
        if (!isSensitiveKeyName(key)) return match
        return `${lead}${key}${eq}[redacted]`
      },
    )
    .replace(
      COLON_UNQUOTED_PAIR_RE,
      (match, key: string, sep: string) => {
        const lower = key.toLowerCase()
        if (lower === 'cookie' || lower === 'set-cookie') return match
        if (!isSensitiveKeyName(key)) return match
        return `${key}${sep}[redacted]`
      },
    )
    .replace(VITE_FS_WIN_HOME_RE, '$1/~')
    .replace(VITE_FS_UNIX_HOME_RE, '$1/~')
    .replace(FILE_URI_WIN_HOME_RE, '~')
    .replace(FILE_URI_UNIX_HOME_RE, '~')
    .replace(JSON_WIN_HOME_RE, '~')
    .replace(WIN_BACKSLASH_HOME_RE, '~')
    .replace(WIN_SLASH_HOME_RE, '~')
    .replace(UNIX_HOME_RE, '$1~')
}
