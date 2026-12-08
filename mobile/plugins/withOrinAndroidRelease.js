'use strict';

const BEGIN_MARKER = '// @orin-android-release-begin';
const END_MARKER = '// @orin-android-release-end';

const ORIN_RELEASE_GRADLE_BLOCK = [
  '    ' + BEGIN_MARKER,
  '    def orinReadSigningProp = { String key ->',
  '        def propVal = project.hasProperty(key) ? project.property(key)?.toString()?.trim() : null',
  '        if (propVal) {',
  '            return propVal',
  '        }',
  '        def envVal = System.getenv(key)?.trim()',
  '        return envVal ? envVal : null',
  '    }',
  '    def orinKeystorePath = orinReadSigningProp("ORIN_ANDROID_KEYSTORE_PATH")',
  '    def orinKeystorePassword = orinReadSigningProp("ORIN_ANDROID_KEYSTORE_PASSWORD")',
  '    def orinKeyAlias = orinReadSigningProp("ORIN_ANDROID_KEY_ALIAS")',
  '    def orinKeyPassword = orinReadSigningProp("ORIN_ANDROID_KEY_PASSWORD")',
  '    def orinHasReleaseSigning = (orinKeystorePath && orinKeystorePassword && orinKeyAlias && orinKeyPassword) ? true : false',
  '    def orinAllowUnsignedDryRun = (orinReadSigningProp("ORIN_ANDROID_ALLOW_UNSIGNED_DRYRUN") == "1")',
  '    def orinIsReleaseTask = gradle.startParameter.taskNames.any { it.toLowerCase().contains("release") }',
  '',
  '    if (orinIsReleaseTask && !orinHasReleaseSigning && !orinAllowUnsignedDryRun) {',
  '        throw new GradleException("ORIN_ANDROID_KEYSTORE_* signing configuration is required for release builds")',
  '    }',
  '',
  '    splits {',
  '        abi {',
  '            enable true',
  '            reset()',
  '            include "arm64-v8a"',
  '            universalApk true',
  '        }',
  '    }',
  '',
  '    signingConfigs {',
  '        release {',
  '            if (orinHasReleaseSigning) {',
  '                storeFile file(orinKeystorePath)',
  '                storePassword orinKeystorePassword',
  '                keyAlias orinKeyAlias',
  '                keyPassword orinKeyPassword',
  '            }',
  '        }',
  '    }',
  '',
  '    buildTypes {',
  '        release {',
  '            if (orinHasReleaseSigning) {',
  '                signingConfig signingConfigs.release',
  '            } else {',
  '                signingConfig null',
  '            }',
  '        }',
  '    }',
  '    ' + END_MARKER,
].join('\n');

/**
 * Finds the matching closing brace index for an opening brace at `openIndex`.
 * @param {string} source
 * @param {number} openIndex
 * @returns {number}
 */
function findMatchingBrace(source, openIndex) {
  let depth = 0;
  let inSingleQuote = false;
  let inDoubleQuote = false;
  let inLineComment = false;
  let inBlockComment = false;

  for (let i = openIndex; i < source.length; i += 1) {
    const ch = source[i];
    const next = source[i + 1];

    if (inLineComment) {
      if (ch === '\n') inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === '*' && next === '/') {
        inBlockComment = false;
        i += 1;
      }
      continue;
    }
    if (inSingleQuote) {
      if (ch === '\\') {
        i += 1;
      } else if (ch === "'") {
        inSingleQuote = false;
      }
      continue;
    }
    if (inDoubleQuote) {
      if (ch === '\\') {
        i += 1;
      } else if (ch === '"') {
        inDoubleQuote = false;
      }
      continue;
    }

    if (ch === '/' && next === '/') {
      inLineComment = true;
      i += 1;
      continue;
    }
    if (ch === '/' && next === '*') {
      inBlockComment = true;
      i += 1;
      continue;
    }
    if (ch === "'") {
      inSingleQuote = true;
      continue;
    }
    if (ch === '"') {
      inDoubleQuote = true;
      continue;
    }

    if (ch === '{') {
      depth += 1;
    } else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        return i;
      }
    }
  }
  return -1;
}

/**
 * Strips any `signingConfig signingConfigs.debug` line inside `buildTypes { release { ... } }`
 * so release builds never silently fall back to the debug keystore.
 * @param {string} gradleText
 * @returns {string}
 */
function stripDebugSigningFromReleaseBuildType(gradleText) {
  const buildTypesRegex = /\bbuildTypes\s*\{/g;
  let result = gradleText;
  let match = buildTypesRegex.exec(result);

  while (match !== null) {
    const btOpen = result.indexOf('{', match.index);
    const btClose = findMatchingBrace(result, btOpen);
    if (btClose === -1) break;

    const btBody = result.slice(btOpen + 1, btClose);
    const relMatch = /\brelease\s*\{/.exec(btBody);
    if (relMatch) {
      const relOpen = btOpen + 1 + relMatch.index + relMatch[0].lastIndexOf('{');
      const relClose = findMatchingBrace(result, relOpen);
      if (relClose !== -1) {
        const relBody = result.slice(relOpen + 1, relClose);
        const cleanedRelBody = relBody.replace(
          /^[ \t]*signingConfig\s*=?\s*signingConfigs\.debug[ \t]*\r?\n?/gm,
          '',
        );
        if (cleanedRelBody !== relBody) {
          result = result.slice(0, relOpen + 1) + cleanedRelBody + result.slice(relClose);
          buildTypesRegex.lastIndex = btOpen + 1;
        }
      }
    }
    match = buildTypesRegex.exec(result);
  }

  return result;
}

/**
 * Pure, idempotent Gradle transformation for Orin Android release builds.
 * Injects arm64-v8a + universal ABI splits and fail-closed `signingConfigs.release`.
 *
 * @param {string} buildGradle
 * @returns {string}
 */
function applyOrinReleaseGradle(buildGradle) {
  if (typeof buildGradle !== 'string' || !buildGradle.trim()) {
    throw new Error('build.gradle content must be a non-empty string');
  }

  let updated = buildGradle;

  // Replace existing Orin block if already applied (idempotent).
  const beginIdx = updated.indexOf(BEGIN_MARKER);
  const endIdx = updated.indexOf(END_MARKER);
  if (beginIdx !== -1 && endIdx !== -1 && endIdx > beginIdx) {
    const lineStart = updated.lastIndexOf('\n', beginIdx);
    const sliceStart = lineStart === -1 ? 0 : lineStart + 1;
    const sliceEnd = endIdx + END_MARKER.length;
    updated = updated.slice(0, sliceStart) + ORIN_RELEASE_GRADLE_BLOCK + updated.slice(sliceEnd);
    return stripDebugSigningFromReleaseBuildType(updated);
  }

  updated = stripDebugSigningFromReleaseBuildType(updated);

  const androidMatch = /(?:^|\n)\s*android\s*\{/.exec(updated);
  if (!androidMatch) {
    throw new Error('Could not find android { ... } block in android/app/build.gradle');
  }

  const openBraceIndex = updated.indexOf('{', androidMatch.index);
  const closeBraceIndex = findMatchingBrace(updated, openBraceIndex);
  if (closeBraceIndex === -1) {
    throw new Error('Could not find matching closing brace for android { ... } block');
  }

  const beforeClose = updated.slice(0, closeBraceIndex).replace(/[ \t]*$/, '');
  const separator = beforeClose.endsWith('\n') ? '\n' : '\n\n';
  const afterClose = updated.slice(closeBraceIndex);

  return `${beforeClose}${separator}${ORIN_RELEASE_GRADLE_BLOCK}\n${afterClose}`;
}

/**
 * Pure, idempotent AndroidManifest.xml transformation enforcing
 * `android:usesCleartextTraffic="false"` on `<application>` and ensuring
 * `REQUEST_INSTALL_PACKAGES` permission is declared for verified APK self-updates.
 *
 * @param {Record<string, any>} androidManifest
 * @returns {Record<string, any>}
 */
function applyOrinAndroidManifest(androidManifest) {
  if (!androidManifest || typeof androidManifest !== 'object') {
    throw new Error('androidManifest must be an object');
  }

  const manifest = androidManifest.manifest ?? (androidManifest.manifest = {});
  if (!Array.isArray(manifest.application) || manifest.application.length === 0) {
    manifest.application = [{ $: {} }];
  }

  const mainApplication = manifest.application[0];
  if (!mainApplication.$ || typeof mainApplication.$ !== 'object') {
    mainApplication.$ = {};
  }
  mainApplication.$['android:usesCleartextTraffic'] = 'false';

  if (!Array.isArray(manifest['uses-permission'])) {
    manifest['uses-permission'] = [];
  }
  const hasInstallPerm = manifest['uses-permission'].some(
    (entry) => entry?.$?.['android:name'] === 'android.permission.REQUEST_INSTALL_PACKAGES',
  );
  if (!hasInstallPerm) {
    manifest['uses-permission'].push({
      $: { 'android:name': 'android.permission.REQUEST_INSTALL_PACKAGES' },
    });
  }

  // Android 11+ (API 30+) package visibility queries so ACTION_VIEW / ACTION_INSTALL_PACKAGE
  // for verified APK updates always resolves the system PackageInstaller.
  if (!Array.isArray(manifest.queries)) {
    manifest.queries = [];
  }
  if (manifest.queries.length === 0) {
    manifest.queries.push({ intent: [] });
  }
  const queryBlock = manifest.queries[0];
  if (!Array.isArray(queryBlock.intent)) {
    queryBlock.intent = [];
  }
  const hasApkViewQuery = queryBlock.intent.some(
    (intentEntry) =>
      intentEntry?.action?.some?.((a) => a?.$?.['android:name'] === 'android.intent.action.VIEW') &&
      intentEntry?.data?.some?.(
        (d) => d?.$?.['android:mimeType'] === 'application/vnd.android.package-archive',
      ),
  );
  if (!hasApkViewQuery) {
    queryBlock.intent.push({
      action: [{ $: { 'android:name': 'android.intent.action.VIEW' } }],
      data: [{ $: { 'android:mimeType': 'application/vnd.android.package-archive' } }],
    });
  }
  const hasInstallPackageQuery = queryBlock.intent.some((intentEntry) =>
    intentEntry?.action?.some?.(
      (a) => a?.$?.['android:name'] === 'android.intent.action.INSTALL_PACKAGE',
    ),
  );
  if (!hasInstallPackageQuery) {
    queryBlock.intent.push({
      action: [{ $: { 'android:name': 'android.intent.action.INSTALL_PACKAGE' } }],
    });
  }

  return androidManifest;
}

/**
 * Ensures the generated adaptive icon XML uses `@android:color/transparent` for its background
 * so the launcher displays only the Orin character with no opaque black backdrop.
 *
 * @param {string} xml
 * @returns {string}
 */
function applyTransparentAdaptiveIconXml(xml) {
  if (typeof xml !== 'string' || !xml.trim()) return xml;
  return xml.replace(
    /<background\s+android:drawable="[^"]*"\s*\/>/g,
    '<background android:drawable="@android:color/transparent"/>',
  );
}

/**
 * Expo Config Plugin for Orin Pulse Android release builds.
 * @param {Record<string, any>} config
 * @returns {Record<string, any>}
 */
function withOrinAndroidRelease(config) {
  // Loaded lazily so unit tests can import the pure helpers without needing Expo runtime.
  const fs = require('fs');
  const path = require('path');
  const {
    withAppBuildGradle,
    withAndroidManifest,
    withDangerousMod,
  } = require('expo/config-plugins');

  let nextConfig = withAppBuildGradle(config, (gradleConfig) => {
    if (gradleConfig.modResults.language !== 'groovy') {
      throw new Error('withOrinAndroidRelease requires Groovy android/app/build.gradle');
    }
    gradleConfig.modResults.contents = applyOrinReleaseGradle(gradleConfig.modResults.contents);
    return gradleConfig;
  });

  nextConfig = withAndroidManifest(nextConfig, (manifestConfig) => {
    manifestConfig.modResults = applyOrinAndroidManifest(manifestConfig.modResults);
    return manifestConfig;
  });

  nextConfig = withDangerousMod(nextConfig, [
    'android',
    async (modConfig) => {
      const resRoot = path.join(modConfig.modRequest.platformProjectRoot, 'app', 'src', 'main', 'res');
      const anyDpiDir = path.join(resRoot, 'mipmap-anydpi-v26');
      for (const fileName of ['ic_launcher.xml', 'ic_launcher_round.xml']) {
        const filePath = path.join(anyDpiDir, fileName);
        if (fs.existsSync(filePath)) {
          const original = fs.readFileSync(filePath, 'utf8');
          const updated = applyTransparentAdaptiveIconXml(original);
          if (updated !== original) {
            fs.writeFileSync(filePath, updated, 'utf8');
          }
        }
      }
      const colorsPath = path.join(resRoot, 'values', 'colors.xml');
      if (fs.existsSync(colorsPath)) {
        const originalColors = fs.readFileSync(colorsPath, 'utf8');
        const updatedColors = originalColors.replace(
          /<color\s+name="iconBackground">[^<]*<\/color>/g,
          '<color name="iconBackground">#00000000</color>',
        );
        if (updatedColors !== originalColors) {
          fs.writeFileSync(colorsPath, updatedColors, 'utf8');
        }
      }
      return modConfig;
    },
  ]);

  return nextConfig;
}

withOrinAndroidRelease.applyOrinReleaseGradle = applyOrinReleaseGradle;
withOrinAndroidRelease.applyOrinAndroidManifest = applyOrinAndroidManifest;
withOrinAndroidRelease.applyTransparentAdaptiveIconXml = applyTransparentAdaptiveIconXml;
withOrinAndroidRelease.default = withOrinAndroidRelease;

module.exports = withOrinAndroidRelease;
