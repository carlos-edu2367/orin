/**
 * Secret redaction mirroring `src/agentos/redaction.py` (Onda 2, R-20).
 *
 * Uses strictly linear regexes (no possessive quantifiers, which are invalid in JS RegExp,
 * and no nested ambiguous quantifiers) and is validated against `tests/fixtures/redaction-cases.json`.
 */

export const REDACTED = '[REDACTED]'
export const EMAIL_REDACTED = '[email]'

export interface RedactOptions {
  keepIds?: boolean
  maskEmails?: boolean
  maskCards?: boolean
}

const SECRET_WORD =
  '(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|credential|cookie|session[_-]?id|auth)'

const PRIVATE_KEY_RE =
  /-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)/gi
const URL_PASSWORD_RE = /(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{0,31}:\/\/[^/\s:@]+):[^@\s/]+@/gi
const URL_QUERY_SECRET_RE =
  /([?&](?:api[_-]?key|access[_-]?token|token|passw(?:or)?d|secret|sig)=)([^&\s#"'<>]+)/gi
const BEARER_RE = /\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}/gi
const ASSIGNMENT_RE = new RegExp(
  `((?:["'](?=[A-Za-z0-9_.-])|(?<![A-Za-z0-9_.-]))(?=[A-Za-z0-9_.-]{0,128}${SECRET_WORD})[A-Za-z0-9_.-]+["']?)(\\s*[:=]\\s*)(\\[REDACTED\\]|"(?:\\\\.|[^"\\\\\\r\\n])*"|'(?:\\\\.|[^'\\\\\\r\\n])*'|[^\\s,;&|)\\]}]+)`,
  'gi',
)
const FLAG_RE = new RegExp(
  `(?<![A-Za-z0-9_-])(--?(?=[A-Za-z0-9_-]{0,128}${SECRET_WORD})[A-Za-z0-9_-]+)([= ]+)(\\[REDACTED\\]|"(?:\\\\.|[^"\\\\\\r\\n])*"|'(?:\\\\.|[^'\\\\\\r\\n])*'|\\S+)`,
  'gi',
)
const KNOWN_TOKENS_RE =
  /(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|glpat-[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,})/g
const CARD_RUN_RE = /(?<![A-Za-z0-9])\d{3,19}(?:[ -]\d{3,19})*(?![A-Za-z0-9])/g
const EMAIL_RE =
  /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![A-Za-z0-9-])/g

const SESSION_ID_ONLY_RE = /^["']?(?:--?)?[A-Za-z0-9_.-]*?session[_-]?id[A-Za-z0-9_.-]*["']?$/i
const NON_SESSION_SECRET_RE =
  /(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|credential|cookie|auth)/i
const SAFE_CORRELATION_ID_RE =
  /^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|(?:conv|turn|req|perm|sess|att|evt|run|sch|exec|corr)_[A-Za-z0-9_-]{2,64}|[0-9a-fA-F]{7,16})$/

export function luhnValid(digits: string): boolean {
  const clean = String(digits || '').replace(/[\s-]+/g, '')
  if (clean.length < 13 || clean.length > 19 || !/^\d+$/.test(clean) || /^0+$/.test(clean)) {
    return false
  }
  let total = 0
  const parity = clean.length % 2
  for (let idx = 0; idx < clean.length; idx += 1) {
    let digit = clean.charCodeAt(idx) - 48
    if (idx % 2 === parity) {
      digit *= 2
      if (digit > 9) {
        digit -= 9
      }
    }
    total += digit
  }
  return total % 10 === 0
}

function unquote(value: string): string {
  if (value.length >= 2 && value[0] === value[value.length - 1] && (value[0] === '"' || value[0] === "'")) {
    return value.slice(1, -1)
  }
  return value
}

function shouldKeepId(name: string, rawValue: string): boolean {
  if (!SESSION_ID_ONLY_RE.test(name) || NON_SESSION_SECRET_RE.test(name)) {
    return false
  }
  return SAFE_CORRELATION_ID_RE.test(unquote(rawValue))
}

function replaceCardRun(raw: string): string {
  const parts = raw.split(/([ -])/)
  const groups: string[] = []
  const seps: string[] = []
  for (let i = 0; i < parts.length; i += 1) {
    if (i % 2 === 0) {
      groups.push(parts[i])
    } else {
      seps.push(parts[i])
    }
  }
  if (groups.length === 1) {
    return luhnValid(groups[0]) ? REDACTED : raw
  }
  let totalDigits = 0
  for (const g of groups) {
    totalDigits += g.length
  }
  if (totalDigits < 13) {
    return raw
  }
  const uniqueSeps = new Set(seps)
  if (totalDigits >= 13 && totalDigits <= 19 && uniqueSeps.size === 1 && luhnValid(raw)) {
    return REDACTED
  }

  const out: string[] = []
  let i = 0
  const n = groups.length
  while (i < n) {
    let matchedEnd = -1
    let acc = groups[i].length
    let sepChar: string | null = null
    if (acc >= 13 && acc <= 19 && luhnValid(groups[i])) {
      matchedEnd = i
    } else {
      for (let j = i + 1; j < n; j += 1) {
        const curSep = seps[j - 1]
        if (sepChar === null) {
          sepChar = curSep
        } else if (curSep !== sepChar) {
          break
        }
        acc += groups[j].length
        if (acc > 19) {
          break
        }
        if (acc >= 13 && luhnValid(groups.slice(i, j + 1).join(''))) {
          matchedEnd = j
          break
        }
      }
    }
    if (matchedEnd >= i) {
      out.push(REDACTED)
      if (matchedEnd < n - 1) {
        out.push(seps[matchedEnd])
      }
      i = matchedEnd + 1
    } else {
      out.push(groups[i])
      if (i < n - 1) {
        out.push(seps[i])
      }
      i += 1
    }
  }
  return out.join('')
}

export function redactText(value: string, options: RedactOptions = {}): string {
  if (!value) {
    return value
  }
  const keepIds = options.keepIds === true
  const maskEmails = options.maskEmails === true
  const maskCards = options.maskCards !== false

  let text = value.replace(PRIVATE_KEY_RE, REDACTED)
  text = text.replace(URL_PASSWORD_RE, (_m, prefix: string) => `${prefix}:${REDACTED}@`)
  text = text.replace(URL_QUERY_SECRET_RE, (_m, prefix: string) => `${prefix}${REDACTED}`)
  text = text.replace(BEARER_RE, (_m, scheme: string) => `${scheme} ${REDACTED}`)
  text = text.replace(ASSIGNMENT_RE, (full, name: string, sep: string, val: string) => {
    if (keepIds && shouldKeepId(name, val)) {
      return full
    }
    return `${name}${sep}${REDACTED}`
  })
  text = text.replace(FLAG_RE, (full, flag: string, sep: string, val: string) => {
    if (keepIds && shouldKeepId(flag, val)) {
      return full
    }
    return `${flag}${sep}${REDACTED}`
  })
  text = text.replace(KNOWN_TOKENS_RE, REDACTED)
  if (maskCards) {
    text = text.replace(CARD_RUN_RE, replaceCardRun)
  }
  if (maskEmails) {
    text = text.replace(EMAIL_RE, EMAIL_REDACTED)
  }
  return text
}
