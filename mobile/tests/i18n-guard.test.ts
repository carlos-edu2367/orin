import enCatalog from '../src/i18n/locales/en.json';
import ptBrCatalog from '../src/i18n/locales/pt-BR.json';
import { resolveLocale, translate } from '../src/i18n';
import {
  compileLiquidGlassEffect,
  LIQUID_GLASS_SKSL,
  resetLiquidGlassShaderCache,
} from '../src/theme/liquidGlassShader';

const EMOJI_REGEX = /\p{Extended_Pictographic}/u;

function flattenCatalog(
  node: Record<string, unknown>,
  prefix = '',
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(node)) {
    const fullKey = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      Object.assign(out, flattenCatalog(value as Record<string, unknown>, fullKey));
    } else if (typeof value === 'string') {
      out[fullKey] = value;
    } else {
      throw new Error(`Invalid non-string leaf at "${fullKey}"`);
    }
  }
  return out;
}

function extractPlaceholders(value: string): string[] {
  const matches = value.match(/\{\{\w+\}\}/g) ?? [];
  return Array.from(new Set(matches)).sort();
}

describe('i18n parity & hygiene guard', () => {
  const enFlat = flattenCatalog(enCatalog as Record<string, unknown>);
  const ptFlat = flattenCatalog(ptBrCatalog as Record<string, unknown>);

  it('maintains 100% EN <-> PT-BR key parity', () => {
    const enKeys = Object.keys(enFlat).sort();
    const ptKeys = Object.keys(ptFlat).sort();
    expect(ptKeys).toEqual(enKeys);
    expect(enKeys.length).toBeGreaterThan(100);
  });

  it('keeps identical {{placeholders}}, zero empty strings, and zero emojis', () => {
    for (const [key, enVal] of Object.entries(enFlat)) {
      const ptVal = ptFlat[key];

      expect(enVal.trim().length).toBeGreaterThan(0);
      expect(ptVal.trim().length).toBeGreaterThan(0);

      expect(EMOJI_REGEX.test(enVal)).toBe(false);
      expect(EMOJI_REGEX.test(ptVal)).toBe(false);

      expect(extractPlaceholders(ptVal)).toEqual(extractPlaceholders(enVal));
    }
  });

  it('translates Dot Pulse Chat strings and resolves locales cleanly', () => {
    expect(resolveLocale('pt')).toBe('pt-BR');
    expect(resolveLocale('pt_BR')).toBe('pt-BR');
    expect(resolveLocale('en-US')).toBe('en');
    expect(resolveLocale(undefined)).toBe('en');

    expect(translate('en', 'chat.placeholder', { name: 'Orin' })).toBe('Message Orin');
    expect(translate('pt-BR', 'chat.placeholder', { name: 'Orin' })).toBe(
      'Envie uma mensagem para Orin',
    );
    expect(translate('en', 'chat.today')).toBe('Today');
    expect(translate('pt-BR', 'chat.today')).toBe('Hoje');
  });

  it('compiles Liquid Glass SkSL shader cleanly via Skia mock', () => {
    resetLiquidGlassShaderCache();
    expect(LIQUID_GLASS_SKSL).toContain('sdRoundedBox');
    const effect = compileLiquidGlassEffect();
    expect(effect).not.toBeNull();
  });
});
