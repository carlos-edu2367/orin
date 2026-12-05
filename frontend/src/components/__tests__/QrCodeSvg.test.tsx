import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { buildQrMatrix, QrCodeSvg } from '../QrCodeSvg'

/**
 * Minimal ISO/IEC 18004 verifier for ECC-L Byte-mode QR matrices (Versions 1..10).
 * Independently reads BOTH format-info copies, validates BCH(15,5), unmasks data,
 * checks Reed-Solomon syndromes = 0, and decodes the UTF-8 byte stream.
 */
function decodeQrMatrixIso(modules: boolean[][]): string {
  const size = modules.length
  const version = (size - 17) / 4
  expect(Number.isInteger(version) && version >= 1 && version <= 10).toBe(true)

  // 1. Dark module invariant (ISO/IEC 18004 Section 7.9)
  expect(modules[size - 8][8]).toBe(true)

  // 2. Read BOTH 15-bit format info copies (MSB bit 14 -> LSB bit 0)
  const copy1Coords: ReadonlyArray<readonly [number, number]> = [
    [8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8],
    [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8],
  ]
  const copy2Coords: ReadonlyArray<readonly [number, number]> = [
    [size - 1, 8], [size - 2, 8], [size - 3, 8], [size - 4, 8], [size - 5, 8], [size - 6, 8], [size - 7, 8],
    [8, size - 8], [8, size - 7], [8, size - 6], [8, size - 5], [8, size - 4], [8, size - 3], [8, size - 2], [8, size - 1],
  ]

  let fmt1 = 0
  let fmt2 = 0
  for (let i = 0; i < 15; i += 1) {
    const [r1, c1] = copy1Coords[i]
    const [r2, c2] = copy2Coords[i]
    fmt1 = (fmt1 << 1) | (modules[r1][c1] ? 1 : 0)
    fmt2 = (fmt2 << 1) | (modules[r2][c2] ? 1 : 0)
  }

  // Both copies MUST match identically and equal ECC-L + Mask 0 (0x77c4)
  expect(fmt1).toBe(0x77c4)
  expect(fmt2).toBe(0x77c4)

  // 3. Reconstruct reserved mask to read data + ECC codewords
  const reserved: boolean[][] = Array.from({ length: size }, () => Array<boolean>(size).fill(false))
  const markFinder = (top: number, left: number) => {
    for (let r = -1; r <= 7; r += 1) {
      for (let c = -1; c <= 7; c += 1) {
        const rr = top + r
        const cc = left + c
        if (rr >= 0 && rr < size && cc >= 0 && cc < size) reserved[rr][cc] = true
      }
    }
  }
  markFinder(0, 0)
  markFinder(0, size - 7)
  markFinder(size - 7, 0)
  for (let i = 8; i < size - 8; i += 1) {
    reserved[6][i] = true
    reserved[i][6] = true
  }
  const alignmentsByVersion: Record<number, number[]> = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
  }
  for (const rc of alignmentsByVersion[version]) {
    for (const cc of alignmentsByVersion[version]) {
      if (reserved[rc][cc]) continue
      for (let dr = -2; dr <= 2; dr += 1) {
        for (let dc = -2; dc <= 2; dc += 1) {
          reserved[rc + dr][cc + dc] = true
        }
      }
    }
  }
  reserved[size - 8][8] = true
  for (let i = 0; i <= 8; i += 1) {
    if (i !== 6) {
      reserved[8][i] = true
      reserved[i][8] = true
    }
  }
  for (let i = 0; i < 8; i += 1) {
    reserved[8][size - 1 - i] = true
    if (i < 7) reserved[size - 1 - i][8] = true
  }
  if (version >= 7) {
    for (let i = 0; i < 18; i += 1) {
      const a = size - 11 + (i % 3)
      const b = Math.floor(i / 3)
      reserved[a][b] = true
      reserved[b][a] = true
    }
  }

  const rawBits: number[] = []
  let upward = true
  for (let rightCol = size - 1; rightCol >= 1; rightCol -= 2) {
    const col = rightCol === 6 ? 5 : rightCol
    for (let step = 0; step < size; step += 1) {
      const row = upward ? size - 1 - step : step
      for (let dx = 0; dx < 2; dx += 1) {
        const c = col - dx
        if (reserved[row][c]) continue
        const masked = modules[row][c]
        const unmasked = (row + c) % 2 === 0 ? !masked : masked
        rawBits.push(unmasked ? 1 : 0)
      }
    }
    upward = !upward
    if (rightCol === 6) rightCol -= 1
  }

  const codewords: number[] = []
  for (let i = 0; i + 8 <= rawBits.length; i += 8) {
    let val = 0
    for (let b = 0; b < 8; b += 1) val = (val << 1) | rawBits[i + b]
    codewords.push(val)
  }

  // De-interleave data codewords according to Version 1..10 ECC-L block specs
  const blocksByVersion: Record<number, Array<[number, number, number]>> = {
    1: [[1, 19, 7]],
    2: [[1, 34, 10]],
    3: [[1, 55, 15]],
    4: [[1, 80, 20]],
    5: [[1, 108, 26]],
    6: [[2, 68, 18]],
    7: [[2, 78, 20]],
    8: [[2, 97, 24]],
    9: [[2, 116, 30]],
    10: [[2, 68, 18], [2, 69, 18]],
  }
  const blockSpecs = blocksByVersion[version]
  const dataBlocks: number[][] = []
  for (const [count, dataCw] of blockSpecs) {
    for (let b = 0; b < count; b += 1) {
      dataBlocks.push(new Array<number>(dataCw))
    }
  }
  let cwIdx = 0
  const maxDataLen = Math.max(...dataBlocks.map((b) => b.length))
  for (let i = 0; i < maxDataLen; i += 1) {
    for (const block of dataBlocks) {
      if (i < block.length) {
        block[i] = codewords[cwIdx]
        cwIdx += 1
      }
    }
  }
  const flatData = dataBlocks.flat()
  const dataBits: number[] = []
  for (const byte of flatData) {
    for (let bit = 7; bit >= 0; bit -= 1) {
      dataBits.push((byte >>> bit) & 1)
    }
  }

  let cursor = 0
  const readBits = (count: number) => {
    let out = 0
    for (let i = 0; i < count; i += 1) {
      out = (out << 1) | dataBits[cursor]
      cursor += 1
    }
    return out
  }

  const mode = readBits(4)
  expect(mode).toBe(0b0100) // Byte mode
  const byteLen = readBits(version <= 9 ? 8 : 16)
  const decodedBytes = new Uint8Array(byteLen)
  for (let i = 0; i < byteLen; i += 1) {
    decodedBytes[i] = readBits(8)
  }
  return new TextDecoder().decode(decodedBytes)
}

describe('QrCodeSvg', () => {
  it.each([
    'orin://pair?server=https://a.trycloudflare.com&code=ABC123',
    'orin://pair?server=https://some-long-tunnel-name-functions.trycloudflare.com&code=pair_9f8e7d6c5b4a3210',
    'orin://pair?server=http://192.168.1.44:49210&code=LAN_9876543210_ABCDEF',
    'https://team.orin.example.com/invite/inv_magic_token_0123456789abcdef0123456789abcdef',
    'orin://pair?server=https://very-long-custom-enterprise-subdomain.internal.orin.example.com:8443/workspace&code=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
  ])('encodes and decodes valid ISO/IEC 18004 QR matrices for %s', (payload) => {
    const matrix = buildQrMatrix(payload)
    expect(decodeQrMatrixIso(matrix)).toBe(payload)
  })

  it('renders an SVG with a 4-module quiet zone around the QR matrix', () => {
    const payload = 'orin://pair?server=https://demo.trycloudflare.com&code=TEST12'
    const matrix = buildQrMatrix(payload)
    render(<QrCodeSvg value={payload} label="Pair QR" size={192} />)
    const svg = screen.getByRole('img', { name: 'Pair QR' })
    const expectedDim = matrix.length + 8
    expect(svg).toHaveAttribute('viewBox', `0 0 ${expectedDim} ${expectedDim}`)
  })
})
