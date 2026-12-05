import { useMemo } from 'react'

type VersionSpec = {
  version: number
  size: number
  maxBytes: number
  blocks: Array<[count: number, dataCw: number, eccCw: number]>
  alignments: number[]
  versionBits?: number
}

// ISO/IEC 18004 Table 9 — ECC Level L, Byte mode (Versions 1..10, up to 271 UTF-8 bytes).
const VERSION_SPECS: readonly VersionSpec[] = [
  { version: 1, size: 21, maxBytes: 17, blocks: [[1, 19, 7]], alignments: [] },
  { version: 2, size: 25, maxBytes: 32, blocks: [[1, 34, 10]], alignments: [6, 18] },
  { version: 3, size: 29, maxBytes: 53, blocks: [[1, 55, 15]], alignments: [6, 22] },
  { version: 4, size: 33, maxBytes: 78, blocks: [[1, 80, 20]], alignments: [6, 26] },
  { version: 5, size: 37, maxBytes: 106, blocks: [[1, 108, 26]], alignments: [6, 30] },
  { version: 6, size: 41, maxBytes: 134, blocks: [[2, 68, 18]], alignments: [6, 34] },
  { version: 7, size: 45, maxBytes: 154, blocks: [[2, 78, 20]], alignments: [6, 22, 38], versionBits: 0x07c94 },
  { version: 8, size: 49, maxBytes: 192, blocks: [[2, 97, 24]], alignments: [6, 24, 42], versionBits: 0x085bc },
  { version: 9, size: 53, maxBytes: 230, blocks: [[2, 116, 30]], alignments: [6, 26, 46], versionBits: 0x09a99 },
  { version: 10, size: 57, maxBytes: 271, blocks: [[2, 68, 18], [2, 69, 18]], alignments: [6, 28, 50], versionBits: 0x0a4d3 },
]

// Format info bits for ECC Level L (01) + Mask Pattern 0 (000), XORed with 0x5412.
const FORMAT_BITS_L_MASK0 = 0x77c4

const GF_EXP = new Uint8Array(512)
const GF_LOG = new Uint8Array(256)
{
  let value = 1
  for (let i = 0; i < 255; i += 1) {
    GF_EXP[i] = value
    GF_LOG[value] = i
    value <<= 1
    if (value & 0x100) value ^= 0x11d
  }
  for (let i = 255; i < 512; i += 1) {
    GF_EXP[i] = GF_EXP[i - 255]
  }
}

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0
  return GF_EXP[GF_LOG[a] + GF_LOG[b]]
}

function rsGenerator(degree: number): Uint8Array {
  let poly: Uint8Array = new Uint8Array([1])
  for (let i = 0; i < degree; i += 1) {
    const next = new Uint8Array(poly.length + 1)
    const factor = GF_EXP[i]
    for (let j = 0; j < poly.length; j += 1) {
      next[j] ^= poly[j]
      next[j + 1] ^= gfMul(poly[j], factor)
    }
    poly = next
  }
  return poly
}

function rsRemainder(data: Uint8Array, eccLen: number): Uint8Array {
  const gen = rsGenerator(eccLen)
  const out = new Uint8Array(eccLen)
  for (let i = 0; i < data.length; i += 1) {
    const factor = data[i] ^ out[0]
    out.copyWithin(0, 1)
    out[eccLen - 1] = 0
    for (let j = 0; j < eccLen; j += 1) {
      out[j] ^= gfMul(gen[j + 1], factor)
    }
  }
  return out
}

function appendBits(bits: number[], value: number, count: number): void {
  for (let i = count - 1; i >= 0; i -= 1) {
    bits.push((value >>> i) & 1)
  }
}

export function buildQrMatrix(text: string): boolean[][] {
  const encoded = new TextEncoder().encode(text)
  const spec = VERSION_SPECS.find((item) => encoded.length <= item.maxBytes) ?? VERSION_SPECS[VERSION_SPECS.length - 1]
  const payload = encoded.length <= spec.maxBytes ? encoded : encoded.slice(0, spec.maxBytes)
  const totalDataCw = spec.blocks.reduce((sum, [count, dataCw]) => sum + count * dataCw, 0)

  const bits: number[] = []
  appendBits(bits, 0b0100, 4) // Byte mode
  appendBits(bits, payload.length, spec.version <= 9 ? 8 : 16)
  for (let i = 0; i < payload.length; i += 1) {
    appendBits(bits, payload[i], 8)
  }

  const maxBits = totalDataCw * 8
  appendBits(bits, 0, Math.min(4, maxBits - bits.length))
  while (bits.length % 8 !== 0) bits.push(0)

  const dataBytes = new Uint8Array(totalDataCw)
  let byteIdx = 0
  for (let i = 0; i < bits.length; i += 8) {
    let b = 0
    for (let j = 0; j < 8; j += 1) b = (b << 1) | bits[i + j]
    dataBytes[byteIdx] = b
    byteIdx += 1
  }
  const padCycle = [0xec, 0x11]
  for (let p = 0; byteIdx < totalDataCw; p += 1) {
    dataBytes[byteIdx] = padCycle[p % 2]
    byteIdx += 1
  }

  const dataBlocks: Uint8Array[] = []
  const eccBlocks: Uint8Array[] = []
  let offset = 0
  for (const [count, dataCw, eccCw] of spec.blocks) {
    for (let b = 0; b < count; b += 1) {
      const slice = dataBytes.slice(offset, offset + dataCw)
      offset += dataCw
      dataBlocks.push(slice)
      eccBlocks.push(rsRemainder(slice, eccCw))
    }
  }

  const codewords: number[] = []
  const maxDataLen = Math.max(...dataBlocks.map((b) => b.length))
  for (let i = 0; i < maxDataLen; i += 1) {
    for (const block of dataBlocks) {
      if (i < block.length) codewords.push(block[i])
    }
  }
  const maxEccLen = Math.max(...eccBlocks.map((b) => b.length))
  for (let i = 0; i < maxEccLen; i += 1) {
    for (const block of eccBlocks) {
      if (i < block.length) codewords.push(block[i])
    }
  }

  const size = spec.size
  const modules: boolean[][] = Array.from({ length: size }, () => Array<boolean>(size).fill(false))
  const reserved: boolean[][] = Array.from({ length: size }, () => Array<boolean>(size).fill(false))

  const setModule = (row: number, col: number, dark: boolean, isFunction = true) => {
    if (row < 0 || row >= size || col < 0 || col >= size) return
    modules[row][col] = dark
    if (isFunction) reserved[row][col] = true
  }

  const drawFinder = (top: number, left: number) => {
    for (let r = -1; r <= 7; r += 1) {
      for (let c = -1; c <= 7; c += 1) {
        const dark = r >= 0 && r <= 6 && c >= 0 && c <= 6 && (
          r === 0 || r === 6 || c === 0 || c === 6 || (r >= 2 && r <= 4 && c >= 2 && c <= 4)
        )
        setModule(top + r, left + c, dark)
      }
    }
  }
  drawFinder(0, 0)
  drawFinder(0, size - 7)
  drawFinder(size - 7, 0)

  for (let i = 8; i < size - 8; i += 1) {
    setModule(6, i, i % 2 === 0)
    setModule(i, 6, i % 2 === 0)
  }

  for (const rCenter of spec.alignments) {
    for (const cCenter of spec.alignments) {
      if (reserved[rCenter][cCenter]) continue
      for (let dr = -2; dr <= 2; dr += 1) {
        for (let dc = -2; dc <= 2; dc += 1) {
          const dist = Math.max(Math.abs(dr), Math.abs(dc))
          setModule(rCenter + dr, cCenter + dc, dist !== 1)
        }
      }
    }
  }

  // Reserve format info areas and dark module
  setModule(size - 8, 8, true)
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

  if (spec.versionBits !== undefined) {
    for (let i = 0; i < 18; i += 1) {
      const bit = ((spec.versionBits >>> i) & 1) === 1
      const a = size - 11 + (i % 3)
      const b = Math.floor(i / 3)
      setModule(a, b, bit)
      setModule(b, a, bit)
    }
  }

  // Place data + ECC bits in standard upward/downward zigzag with Mask 0 ((row + col) % 2 === 0)
  const totalStreamBits = codewords.length * 8
  let bitIndex = 0
  let upward = true
  for (let rightCol = size - 1; rightCol >= 1; rightCol -= 2) {
    const col = rightCol === 6 ? 5 : rightCol
    for (let step = 0; step < size; step += 1) {
      const row = upward ? size - 1 - step : step
      for (let dx = 0; dx < 2; dx += 1) {
        const c = col - dx
        if (reserved[row][c]) continue
        const rawBit = bitIndex < totalStreamBits
          ? ((codewords[bitIndex >> 3] >>> (7 - (bitIndex & 7))) & 1) === 1
          : false
        bitIndex += 1
        const masked = ((row + c) % 2 === 0) ? !rawBit : rawBit
        modules[row][c] = masked
      }
    }
    upward = !upward
    if (rightCol === 6) rightCol -= 1
  }

  // Write format info (15 bits, MSB=bit14 first) into both ISO/IEC 18004 copies
  const fmt = (idx: number) => ((FORMAT_BITS_L_MASK0 >>> idx) & 1) === 1
  const copy1Coords: ReadonlyArray<readonly [number, number]> = [
    [8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8],
    [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8],
  ]
  const copy2Coords: ReadonlyArray<readonly [number, number]> = [
    [size - 1, 8], [size - 2, 8], [size - 3, 8], [size - 4, 8], [size - 5, 8], [size - 6, 8], [size - 7, 8],
    [8, size - 8], [8, size - 7], [8, size - 6], [8, size - 5], [8, size - 4], [8, size - 3], [8, size - 2], [8, size - 1],
  ]
  for (let i = 0; i < 15; i += 1) {
    const bit = fmt(14 - i)
    const [r1, c1] = copy1Coords[i]
    const [r2, c2] = copy2Coords[i]
    modules[r1][c1] = bit
    modules[r2][c2] = bit
  }

  return modules
}

export type QrCodeSvgProps = {
  value: string
  size?: number
  label?: string
  className?: string
}

export function QrCodeSvg({ value, size = 184, label = 'QR Code', className }: QrCodeSvgProps) {
  const matrix = useMemo(() => buildQrMatrix(value), [value])
  // ISO/IEC 18004 requires a minimum 4-module quiet zone for reliable camera scanning.
  const quiet = 4
  const dim = matrix.length + quiet * 2
  const pathData = useMemo(() => {
    const segments: string[] = []
    for (let r = 0; r < matrix.length; r += 1) {
      const row = matrix[r]
      for (let c = 0; c < row.length; c += 1) {
        if (row[c]) {
          segments.push(`M${c + quiet},${r + quiet}h1v1h-1z`)
        }
      }
    }
    return segments.join('')
  }, [matrix])

  return (
    <div className={className ? `qr-code ${className}` : 'qr-code'} data-qr-value={value}>
      <svg
        role="img"
        aria-label={label}
        width={size}
        height={size}
        viewBox={`0 0 ${dim} ${dim}`}
        shapeRendering="crispEdges"
        className="qr-code__svg"
      >
        <rect width={dim} height={dim} className="qr-code__bg" />
        <path d={pathData} className="qr-code__fg" />
      </svg>
    </div>
  )
}
