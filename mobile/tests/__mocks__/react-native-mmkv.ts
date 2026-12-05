const stores = new Map<string, Map<string, string>>();

function getBackingMap(id: string): Map<string, string> {
  let map = stores.get(id);
  if (!map) {
    map = new Map<string, string>();
    stores.set(id, map);
  }
  return map;
}

export class MMKV {
  readonly id: string;

  constructor(config?: { id?: string }) {
    this.id = config?.id ?? 'mmkv.default';
  }

  getString(key: string): string | undefined {
    return getBackingMap(this.id).get(key);
  }

  set(key: string, value: string | number | boolean): void {
    getBackingMap(this.id).set(key, String(value));
  }

  delete(key: string): void {
    getBackingMap(this.id).delete(key);
  }

  getAllKeys(): string[] {
    return Array.from(getBackingMap(this.id).keys());
  }

  clearAll(): void {
    getBackingMap(this.id).clear();
  }
}

export function __resetMockMMKV(): void {
  stores.clear();
}

export function __getMockMMKVStoreIds(): string[] {
  return Array.from(stores.keys());
}
