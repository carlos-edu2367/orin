export const CryptoDigestAlgorithm = {
  SHA256: 'SHA-256',
} as const;

let uuidCounter = 0;

function toUtf8Bytes(input: string): Uint8Array {
  const bytes: number[] = [];
  for (let i = 0; i < input.length; i += 1) {
    bytes.push(input.charCodeAt(i) & 0xff);
  }
  return new Uint8Array(bytes);
}

export const digestStringAsync = jest.fn(
  async (_algorithm: string, data: string): Promise<string> => {
    const webCrypto = (
      globalThis as unknown as {
        crypto?: {
          subtle?: {
            digest(algo: string, buf: Uint8Array): Promise<ArrayBuffer>;
          };
        };
      }
    ).crypto;

    if (webCrypto?.subtle) {
      const digest = await webCrypto.subtle.digest('SHA-256', toUtf8Bytes(data));
      return Array.from(new Uint8Array(digest))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('');
    }
    return data.padEnd(64, '0').slice(0, 64);
  },
);

export const digest = jest.fn(
  async (_algorithm: string, data: ArrayBuffer | ArrayBufferView): Promise<ArrayBuffer> => {
    const bytes =
      data instanceof ArrayBuffer
        ? new Uint8Array(data)
        : new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    const webCrypto = (
      globalThis as unknown as {
        crypto?: {
          subtle?: {
            digest(algo: string, buf: Uint8Array): Promise<ArrayBuffer>;
          };
        };
      }
    ).crypto;
    if (webCrypto?.subtle) {
      return webCrypto.subtle.digest('SHA-256', bytes);
    }
    const fallback = new Uint8Array(32);
    for (let i = 0; i < bytes.length; i += 1) {
      fallback[i % 32] = (fallback[i % 32] + bytes[i]) & 0xff;
    }
    return fallback.buffer;
  },
);

export const randomUUID = jest.fn(() => {
  uuidCounter += 1;
  return `00000000-0000-4000-8000-${String(uuidCounter).padStart(12, '0')}`;
});
