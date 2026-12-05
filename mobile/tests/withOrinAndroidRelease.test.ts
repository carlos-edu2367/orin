import {
  applyOrinAndroidManifest,
  applyOrinReleaseGradle,
} from '../plugins/withOrinAndroidRelease';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const fs = require('fs') as {
  existsSync(p: string): boolean;
  readFileSync(p: string, enc?: string): string | Uint8Array;
};
// eslint-disable-next-line @typescript-eslint/no-require-imports
const path = require('path') as {
  join(...parts: string[]): string;
  resolve(...parts: string[]): string;
};

const SAMPLE_EXPO_BUILD_GRADLE = `
apply plugin: "com.android.application"

android {
    ndkVersion rootProject.ext.ndkVersion
    compileSdk rootProject.ext.compileSdkVersion

    defaultConfig {
        applicationId 'dev.orin.pulse'
        minSdkVersion rootProject.ext.minSdkVersion
        targetSdkVersion rootProject.ext.targetSdkVersion
        versionCode 10000
        versionName "1.0.0"
    }

    signingConfigs {
        debug {
            storeFile file('debug.keystore')
            storePassword 'android'
            keyAlias 'androiddebugkey'
            keyPassword 'android'
        }
    }

    buildTypes {
        debug {
            signingConfig signingConfigs.debug
        }
        release {
            signingConfig signingConfigs.debug
            minifyEnabled false
            proguardFiles getDefaultProguardFile("proguard-android.txt"), "proguard-rules.pro"
        }
    }
}

dependencies {
    implementation("com.facebook.react:react-android")
}
`;

describe('withOrinAndroidRelease Expo Config Plugin', () => {
  it('injects arm64-v8a + universal ABI splits and fail-closed signingConfigs.release', () => {
    const transformed = applyOrinReleaseGradle(SAMPLE_EXPO_BUILD_GRADLE);

    // ABI splits
    expect(transformed).toContain('splits {');
    expect(transformed).toContain('include "arm64-v8a"');
    expect(transformed).toContain('universalApk true');

    // All 4 keystore env/property variables
    expect(transformed).toContain('ORIN_ANDROID_KEYSTORE_PATH');
    expect(transformed).toContain('ORIN_ANDROID_KEYSTORE_PASSWORD');
    expect(transformed).toContain('ORIN_ANDROID_KEY_ALIAS');
    expect(transformed).toContain('ORIN_ANDROID_KEY_PASSWORD');

    // Valid Groovy boolean ternary (never JavaScript Boolean(...))
    expect(transformed).not.toContain('Boolean(');
    expect(transformed).toContain(
      'def orinHasReleaseSigning = (orinKeystorePath && orinKeystorePassword && orinKeyAlias && orinKeyPassword) ? true : false',
    );

    // Fail-closed GradleException and explicit dry-run opt-in
    expect(transformed).toContain(
      'throw new GradleException("ORIN_ANDROID_KEYSTORE_* signing configuration is required for release builds")',
    );
    expect(transformed).toContain('ORIN_ANDROID_ALLOW_UNSIGNED_DRYRUN');

    // Wires release buildType to signingConfigs.release and never falls back to signingConfigs.debug
    expect(transformed).toContain('signingConfig signingConfigs.release');
    const releaseSectionMatch = /buildTypes\s*\{\s*debug\s*\{[\s\S]*?\}\s*release\s*\{([\s\S]*?)\}/.exec(
      transformed,
    );
    expect(releaseSectionMatch).not.toBeNull();
    expect(releaseSectionMatch?.[1]).not.toContain('signingConfigs.debug');
  });

  it('is strictly idempotent when applied multiple times to build.gradle', () => {
    const once = applyOrinReleaseGradle(SAMPLE_EXPO_BUILD_GRADLE);
    const twice = applyOrinReleaseGradle(once);
    expect(twice).toBe(once);
  });

  it('enforces android:usesCleartextTraffic="false" on AndroidManifest.xml idempotently', () => {
    const manifest: Record<string, any> = {
      manifest: {
        application: [
          {
            $: {
              'android:name': '.MainApplication',
              'android:usesCleartextTraffic': 'true',
            },
          },
        ],
      },
    };

    const once = applyOrinAndroidManifest(manifest);
    expect(once.manifest.application[0].$['android:usesCleartextTraffic']).toBe('false');

    const twice = applyOrinAndroidManifest(once);
    expect(twice.manifest.application[0].$['android:usesCleartextTraffic']).toBe('false');
    expect(twice.manifest.application[0].$['android:name']).toBe('.MainApplication');
  });

  it('throws when build.gradle has no android { ... } block', () => {
    expect(() => applyOrinReleaseGradle('apply plugin: "java"\n')).toThrow(
      /Could not find android/,
    );
  });

  it('configures transparent Orin mascot icons in mobile/app.json and ships valid PNG assets', () => {
    const mobileRoot = path.resolve(process.cwd());
    const appJson = JSON.parse(fs.readFileSync(path.join(mobileRoot, 'app.json'), 'utf8') as string);
    const expo = appJson.expo;
    expect(expo.icon).toBe('./assets/icon.png');
    expect(expo.ios?.icon).toBe('./assets/icon.png');
    expect(expo.android?.icon).toBe('./assets/icon.png');
    expect(expo.android?.adaptiveIcon?.foregroundImage).toBe('./assets/adaptive-icon.png');
    expect(expo.android?.adaptiveIcon?.monochromeImage).toBe('./assets/notification-icon.png');
    expect(expo.splash?.image).toBe('./assets/splash-icon.png');

    for (const relPath of [
      expo.icon,
      expo.android.adaptiveIcon.foregroundImage,
      expo.android.adaptiveIcon.monochromeImage,
      expo.splash.image,
    ]) {
      const fullPath = path.resolve(mobileRoot, relPath);
      expect(fs.existsSync(fullPath)).toBe(true);
      const raw = fs.readFileSync(fullPath) as Uint8Array;
      // PNG magic header
      expect(Array.from(raw.slice(0, 8))).toEqual([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    }
  });
});
