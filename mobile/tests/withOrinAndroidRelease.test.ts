import {
  applyOrinAndroidManifest,
  applyOrinReleaseGradle,
} from '../plugins/withOrinAndroidRelease';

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
});
