/**
 * Streaming FIPS 180-4 SHA-256 implementation for arbitrary binary streams.
 *
 * Processes data incrementally in 64-byte blocks with zero per-block allocations,
 * allowing large Android APKs (100+ MB) to be hashed safely in small chunks without
 * loading the entire file into JVM or JS heap memory.
 */

const K = new Int32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

export class Sha256Hasher {
  private h0 = 0x6a09e667 | 0;
  private h1 = 0xbb67ae85 | 0;
  private h2 = 0x3c6ef372 | 0;
  private h3 = 0xa54ff53a | 0;
  private h4 = 0x510e527f | 0;
  private h5 = 0x9b05688c | 0;
  private h6 = 0x1f83d9ab | 0;
  private h7 = 0x5be0cd19 | 0;

  private readonly block = new Uint8Array(64);
  private readonly w = new Int32Array(64);
  private blockLen = 0;
  private totalBytes = 0;
  private finalized = false;

  update(data: Uint8Array): this {
    if (this.finalized) {
      throw new Error('Sha256Hasher cannot be updated after digest()');
    }
    const len = data.length;
    if (len === 0) return this;

    this.totalBytes += len;
    let offset = 0;

    if (this.blockLen > 0) {
      const needed = 64 - this.blockLen;
      if (len < needed) {
        this.block.set(data, this.blockLen);
        this.blockLen += len;
        return this;
      }
      this.block.set(data.subarray(0, needed), this.blockLen);
      this.compress(this.block, 0);
      this.blockLen = 0;
      offset = needed;
    }

    while (offset + 64 <= len) {
      this.compress(data, offset);
      offset += 64;
    }

    if (offset < len) {
      this.block.set(data.subarray(offset), 0);
      this.blockLen = len - offset;
    }

    return this;
  }

  digest(): Uint8Array {
    if (!this.finalized) {
      this.finalized = true;
      const block = this.block;
      let pos = this.blockLen;

      block[pos++] = 0x80;
      if (pos > 56) {
        block.fill(0, pos, 64);
        this.compress(block, 0);
        pos = 0;
      }
      block.fill(0, pos, 56);

      // Append 64-bit big-endian bit length (exact up to 2^53 - 1 bytes).
      const bitLenHigh = Math.floor(this.totalBytes / 0x20000000) >>> 0;
      const bitLenLow = (this.totalBytes << 3) >>> 0;

      block[56] = (bitLenHigh >>> 24) & 0xff;
      block[57] = (bitLenHigh >>> 16) & 0xff;
      block[58] = (bitLenHigh >>> 8) & 0xff;
      block[59] = bitLenHigh & 0xff;
      block[60] = (bitLenLow >>> 24) & 0xff;
      block[61] = (bitLenLow >>> 16) & 0xff;
      block[62] = (bitLenLow >>> 8) & 0xff;
      block[63] = bitLenLow & 0xff;

      this.compress(block, 0);
      this.blockLen = 0;
    }

    const out = new Uint8Array(32);
    const words = [this.h0, this.h1, this.h2, this.h3, this.h4, this.h5, this.h6, this.h7];
    for (let i = 0; i < 8; i += 1) {
      const word = words[i];
      const base = i * 4;
      out[base] = (word >>> 24) & 0xff;
      out[base + 1] = (word >>> 16) & 0xff;
      out[base + 2] = (word >>> 8) & 0xff;
      out[base + 3] = word & 0xff;
    }
    return out;
  }

  digestHex(): string {
    const bytes = this.digest();
    let hex = '';
    for (let i = 0; i < bytes.length; i += 1) {
      hex += bytes[i].toString(16).padStart(2, '0');
    }
    return hex;
  }

  private compress(buf: Uint8Array, offset: number): void {
    const w = this.w;

    for (let i = 0; i < 16; i += 1) {
      const j = offset + i * 4;
      w[i] = ((buf[j] << 24) | (buf[j + 1] << 16) | (buf[j + 2] << 8) | buf[j + 3]) | 0;
    }

    for (let i = 16; i < 64; i += 1) {
      const w15 = w[i - 15];
      const s0 = ((w15 >>> 7) | (w15 << 25)) ^ ((w15 >>> 18) | (w15 << 14)) ^ (w15 >>> 3);
      const w2 = w[i - 2];
      const s1 = ((w2 >>> 17) | (w2 << 15)) ^ ((w2 >>> 19) | (w2 << 13)) ^ (w2 >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
    }

    let a = this.h0;
    let b = this.h1;
    let c = this.h2;
    let d = this.h3;
    let e = this.h4;
    let f = this.h5;
    let g = this.h6;
    let h = this.h7;

    for (let i = 0; i < 64; i += 1) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K[i] + w[i]) | 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) | 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) | 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) | 0;
    }

    this.h0 = (this.h0 + a) | 0;
    this.h1 = (this.h1 + b) | 0;
    this.h2 = (this.h2 + c) | 0;
    this.h3 = (this.h3 + d) | 0;
    this.h4 = (this.h4 + e) | 0;
    this.h5 = (this.h5 + f) | 0;
    this.h6 = (this.h6 + g) | 0;
    this.h7 = (this.h7 + h) | 0;
  }
}

export function sha256Hex(data: Uint8Array): string {
  return new Sha256Hasher().update(data).digestHex();
}
