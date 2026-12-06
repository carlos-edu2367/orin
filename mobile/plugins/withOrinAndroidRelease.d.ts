export function applyOrinReleaseGradle(buildGradle: string): string;
export function applyOrinAndroidManifest<T extends Record<string, unknown>>(androidManifest: T): T;
export function applyTransparentAdaptiveIconXml(xml: string): string;
declare function withOrinAndroidRelease<T extends Record<string, unknown>>(config: T): T;
export default withOrinAndroidRelease;
