import { Skia } from '@shopify/react-native-skia';

/**
 * Orin Liquid Glass SkSL RuntimeEffect shader.
 * Renders a rounded frosted panel with:
 * - 1px refractive edge rim
 * - Top specular sheen falloff
 * - Subtle vertical frosted depth gradient
 */
export const LIQUID_GLASS_SKSL = `
uniform float2 iResolution;
uniform float iRadius;
uniform float iIntensity;
uniform float4 iTint;
uniform float4 iBorderTint;
uniform float4 iSpecularTint;

float sdRoundedBox(float2 p, float2 b, float r) {
  float2 q = abs(p) - b + float2(r);
  return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}

half4 main(float2 fragCoord) {
  float2 size = max(iResolution, float2(1.0));
  float2 uv = fragCoord / size;
  float2 halfSize = size * 0.5;
  float radius = clamp(iRadius, 0.0, min(halfSize.x, halfSize.y));

  float dist = sdRoundedBox(fragCoord - halfSize, halfSize, radius);
  if (dist > 0.5) {
    return half4(0.0);
  }

  float aa = clamp(0.5 - dist, 0.0, 1.0);
  float intensity = clamp(iIntensity, 0.25, 1.6);

  // Subtle vertical frosted depth
  float depthGrad = mix(1.06, 0.92, clamp(uv.y, 0.0, 1.0));
  float3 baseRgb = iTint.rgb * depthGrad;
  float baseAlpha = clamp(iTint.a * mix(0.85, 1.1, intensity * 0.6), 0.0, 1.0);

  // Top specular sheen
  float topFalloff = exp(-uv.y * 5.2) * (1.0 - abs(uv.x - 0.5) * 0.55);
  float specularStrength = topFalloff * iSpecularTint.a * 0.55 * intensity;
  baseRgb = mix(baseRgb, iSpecularTint.rgb, clamp(specularStrength, 0.0, 0.65));

  // 1px refractive inner edge highlight
  float edgeBand = smoothstep(-2.0, -0.4, dist) * (1.0 - smoothstep(-0.2, 0.5, dist));
  float edgeTopBias = mix(1.15, 0.55, uv.y);
  float rimAlpha = clamp(edgeBand * iBorderTint.a * edgeTopBias * intensity, 0.0, 1.0);

  float3 finalRgb = mix(baseRgb, iBorderTint.rgb, rimAlpha);
  float finalAlpha = clamp(max(baseAlpha, rimAlpha), 0.0, 1.0) * aa;

  return half4(finalRgb * finalAlpha, finalAlpha);
}
`;

export interface CompiledSkiaRuntimeEffect {
  readonly source: () => string;
}

let cachedEffect: ReturnType<typeof Skia.RuntimeEffect.Make> | undefined;

/**
 * Compiles and caches the Liquid Glass SkSL shader safely.
 * Returns null if Skia RuntimeEffect is unavailable in the current environment.
 */
export function compileLiquidGlassEffect(): ReturnType<typeof Skia.RuntimeEffect.Make> {
  if (cachedEffect !== undefined) {
    return cachedEffect;
  }
  try {
    if (!Skia?.RuntimeEffect?.Make) {
      cachedEffect = null;
      return null;
    }
    cachedEffect = Skia.RuntimeEffect.Make(LIQUID_GLASS_SKSL) ?? null;
    return cachedEffect;
  } catch {
    cachedEffect = null;
    return null;
  }
}

export function resetLiquidGlassShaderCache(): void {
  cachedEffect = undefined;
}
