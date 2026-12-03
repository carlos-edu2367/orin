import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'
import { REDACTED, luhnValid, redactText } from '../../src/lib/redaction'

interface RedactionCase {
  name: string
  input: string
  redacted: string
  redacted_keeping_ids: string
  mask_emails: boolean
}

const fixturePath = path.resolve(process.cwd(), '../tests/fixtures/redaction-cases.json')
const cases: RedactionCase[] = JSON.parse(fs.readFileSync(fixturePath, 'utf-8'))

describe('shared redaction fixture (R-20)', () => {
  it('loads at least 65 shared cases', () => {
    expect(cases.length).toBeGreaterThanOrEqual(65)
  })

  for (const item of cases) {
    it(`redacts case: ${item.name}`, () => {
      const actual = redactText(item.input, {
        keepIds: false,
        maskEmails: item.mask_emails,
      })
      expect(actual).toBe(item.redacted)

      const actualKeepIds = redactText(item.input, {
        keepIds: true,
        maskEmails: item.mask_emails,
      })
      expect(actualKeepIds).toBe(item.redacted_keeping_ids)

      // Idempotency
      expect(
        redactText(actual, { keepIds: false, maskEmails: item.mask_emails }),
      ).toBe(actual)
    })
  }

  it('validates Luhn numbers accurately', () => {
    expect(luhnValid('4111-1111-1111-1111')).toBe(true)
    expect(luhnValid('4111 1111 1111 1112')).toBe(false)
    expect(luhnValid('0000000000000000')).toBe(false)
    expect(luhnValid('123456789012')).toBe(false)
  })

  it('stays linear on 100 KB adversarial inputs (< 200 ms)', () => {
    const payloads = [
      'token_' + 'a'.repeat(100_000),
      '"token_'.repeat(15_000),
      'token' + ' '.repeat(100_000),
      '--token' + ' '.repeat(100_000),
      '1234-'.repeat(20_000),
      '1'.repeat(100_000),
      'https://user:pass'.repeat(6_000),
      '-----BEGIN '.repeat(10_000),
      `token="${'\\a'.repeat(50_000)}`,
    ]
    for (const payload of payloads) {
      const start = performance.now()
      const out = redactText(payload)
      const elapsed = performance.now() - start
      expect(typeof out).toBe('string')
      expect(elapsed).toBeLessThan(200)
    }
    expect(REDACTED).toBe('[REDACTED]')
  })
})
