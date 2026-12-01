import { describe, expect, it } from 'vitest'
import { isSensitiveKeyName, redactDiagnosticText } from '../redactDiagnostic'
import cases from './redactDiagnostic.cases.json'

type RedactCase = {
  name: string
  category: string
  input: string
  expected: string
}

describe('redactDiagnosticText (B-01 R2 / B-03 R1 / R-14)', () => {
  it.each(cases as RedactCase[])('$name', ({ input, expected }) => {
    const out = redactDiagnosticText(input)
    expect(out).toBe(expected)
    // Redação deve ser idempotente (não corrompe nem re-redige saídas já sanitizadas)
    expect(redactDiagnosticText(out)).toBe(expected)
  })

  it('classifica nomes de chave por segmentos e pares sem disparar em key isolado', () => {
    expect(isSensitiveKeyName('OPENAI_API_KEY')).toBe(true)
    expect(isSensitiveKeyName('AWS_SECRET_ACCESS_KEY')).toBe(true)
    expect(isSensitiveKeyName('apiKey')).toBe(true)
    expect(isSensitiveKeyName('x-csrf-token')).toBe(true)
    expect(isSensitiveKeyName('db.passwd')).toBe(true)
    expect(isSensitiveKeyName('docker_pat')).toBe(true)
    expect(isSensitiveKeyName('sshPassphrase')).toBe(true)
    expect(isSensitiveKeyName('key')).toBe(false)
    expect(isSensitiveKeyName('pk_conversation_id')).toBe(false)
    expect(isSensitiveKeyName('ok')).toBe(false)
  })
})
