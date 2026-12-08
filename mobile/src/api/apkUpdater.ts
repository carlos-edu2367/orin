import * as FileSystem from 'expo-file-system';
import * as IntentLauncher from 'expo-intent-launcher';
import { Linking, Platform } from 'react-native';
import { parseUrlParts } from '../utils/url';
import { Sha256Hasher } from './sha256';
import type { MobileCompatibilityResponse } from './types';

export const ANDROID_APK_MIME_TYPE = 'application/vnd.android.package-archive';
/** Intent.FLAG_GRANT_READ_URI_PERMISSION (0x00000001). Do NOT combine with FLAG_ACTIVITY_NEW_TASK when using startActivityForResult. */
export const ANDROID_FLAG_GRANT_READ_URI_PERMISSION = 1;
export const ANDROID_ACTION_VIEW = 'android.intent.action.VIEW';
export const ANDROID_ACTION_INSTALL_PACKAGE = 'android.intent.action.INSTALL_PACKAGE';
export const ANDROID_ACTION_MANAGE_UNKNOWN_APP_SOURCES =
  'android.settings.MANAGE_UNKNOWN_APP_SOURCES';
export const ORIN_ANDROID_PACKAGE_NAME = 'dev.orin.pulse';

/**
 * Chunk size used when streaming an APK from disk to compute its SHA-256 digest.
 * 1 MiB keeps Android JVM Base64 allocation under ~4 MiB per read (avoiding OutOfMemoryError
 * on 100+ MiB universal APKs) while keeping bridge round-trips low.
 */
export const APK_SHA256_CHUNK_BYTES = 1024 * 1024;

export interface ParsedSemver {
  readonly major: number;
  readonly minor: number;
  readonly patch: number;
  readonly prerelease: string | null;
}

const SEMVER_REGEX = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/;
const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/i;

export function parseSemver(version: string): ParsedSemver {
  const match = SEMVER_REGEX.exec(version.trim());
  if (!match) {
    throw new Error(`Invalid SemVer string: "${version}"`);
  }
  return {
    major: Number.parseInt(match[1], 10),
    minor: Number.parseInt(match[2], 10),
    patch: Number.parseInt(match[3], 10),
    prerelease: match[4] ?? null,
  };
}

/**
 * Compares two SemVer strings (`-1` if a < b, `0` if equal, `1` if a > b).
 */
export function compareSemver(a: string, b: string): -1 | 0 | 1 {
  const pa = parseSemver(a);
  const pb = parseSemver(b);

  if (pa.major !== pb.major) return pa.major < pb.major ? -1 : 1;
  if (pa.minor !== pb.minor) return pa.minor < pb.minor ? -1 : 1;
  if (pa.patch !== pb.patch) return pa.patch < pb.patch ? -1 : 1;

  // Release version is higher than prerelease of same major.minor.patch
  if (pa.prerelease === pb.prerelease) return 0;
  if (pa.prerelease === null) return 1;
  if (pb.prerelease === null) return -1;
  return pa.prerelease < pb.prerelease ? -1 : 1;
}

export function isValidSha256Hex(value: string | null | undefined): value is string {
  return typeof value === 'string' && SHA256_HEX_REGEX.test(value.trim());
}

export type UpdateBlockedReason =
  | 'downgrade_blocked'
  | 'insecure_download_url'
  | 'missing_download_url'
  | 'missing_checksum'
  | 'invalid_checksum';

export interface UpdateEvaluation {
  readonly currentVersion: string;
  readonly latestVersion: string;
  readonly minVersion: string;
  readonly updateAvailable: boolean;
  readonly required: boolean;
  readonly downloadUrl: string | null;
  readonly expectedSha256: string | null;
  readonly blockedReason: UpdateBlockedReason | null;
}

function isValidHttpsUrl(raw: string): boolean {
  const parsed = parseUrlParts(raw);
  if (!parsed) return false;
  return (
    parsed.protocol === 'https:' &&
    Boolean(parsed.hostname) &&
    !parsed.username &&
    !parsed.password
  );
}

/**
 * Evaluates whether a newer APK update is safely available for download.
 * - Strictly blocks downgrades (`latest < current`).
 * - Strictly enforces `https://` download URLs (never `http://` or custom schemes).
 * - Validates SHA-256 format when provided.
 */
export function evaluateUpdateAvailability(
  currentVersion: string,
  compat: MobileCompatibilityResponse,
): UpdateEvaluation {
  const minCmp = compareSemver(currentVersion, compat.min_apk_version);
  const latestCmp = compareSemver(currentVersion, compat.latest_apk_version);
  const required = minCmp < 0;

  if (latestCmp > 0) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: 'downgrade_blocked',
    };
  }

  if (latestCmp === 0) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: null,
    };
  }

  const rawUrl = (compat.apk_download_url ?? '').trim();
  if (!rawUrl) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: 'missing_download_url',
    };
  }

  if (!isValidHttpsUrl(rawUrl)) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: 'insecure_download_url',
    };
  }

  const rawSha = (compat.sha256 ?? '').trim().toLowerCase();
  if (!rawSha) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: 'missing_checksum',
    };
  }

  if (!isValidSha256Hex(rawSha)) {
    return {
      currentVersion,
      latestVersion: compat.latest_apk_version,
      minVersion: compat.min_apk_version,
      updateAvailable: false,
      required,
      downloadUrl: null,
      expectedSha256: null,
      blockedReason: 'invalid_checksum',
    };
  }

  return {
    currentVersion,
    latestVersion: compat.latest_apk_version,
    minVersion: compat.min_apk_version,
    updateAvailable: true,
    required,
    downloadUrl: rawUrl,
    expectedSha256: rawSha,
    blockedReason: null,
  };
}

/**
 * Constant-time SHA-256 hex digest verification for downloaded APKs.
 */
export function verifyApkSha256(actualHex: string, expectedHex: string): boolean {
  const actual = actualHex.trim().toLowerCase();
  const expected = expectedHex.trim().toLowerCase();
  if (!SHA256_HEX_REGEX.test(actual) || !SHA256_HEX_REGEX.test(expected)) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < 64; i += 1) {
    diff |= actual.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return diff === 0;
}

export interface ApkDownloadProgress {
  readonly phase: 'downloading' | 'verifying';
  readonly ratio: number | null;
}

export interface ApkInstallDeps {
  readonly getContentUriAsync?: (fileUri: string) => Promise<string>;
  readonly startActivityAsync?: (
    action: string,
    params?: IntentLauncher.IntentLauncherParams,
  ) => Promise<IntentLauncher.IntentLauncherResult>;
  readonly platformOs?: string;
}

export type ApkInstallResult =
  | {
      readonly ok: true;
      readonly contentUri: string;
      readonly resultCode: number;
    }
  | {
      readonly ok: false;
      readonly reason: 'unsupported_platform' | 'content_uri_failed' | 'install_intent_failed';
      readonly errorMessage?: string;
    };

export interface ApkDownloadDeps extends ApkInstallDeps {
  readonly cacheDirectory?: string | null;
  readonly downloadAsync?: (
    uri: string,
    fileUri: string,
  ) => Promise<{ readonly uri: string; readonly status: number }>;
  readonly computeFileSha256?: (fileUri: string) => Promise<string>;
  readonly deleteAsync?: (fileUri: string, options?: { idempotent?: boolean }) => Promise<void>;
  readonly onProgress?: (progress: ApkDownloadProgress) => void;
}

export type ApkDownloadResult =
  | {
      readonly ok: true;
      readonly fileUri: string;
      readonly sha256: string;
    }
  | {
      readonly ok: false;
      readonly reason:
        | 'update_unavailable'
        | 'insecure_download_url'
        | 'missing_checksum'
        | 'invalid_checksum'
        | 'download_failed'
        | 'checksum_mismatch';
      readonly expectedSha256?: string | null;
      readonly actualSha256?: string | null;
    };

const BASE64_LOOKUP = (() => {
  const table = new Int16Array(128).fill(-1);
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  for (let i = 0; i < alphabet.length; i += 1) {
    table[alphabet.charCodeAt(i)] = i;
  }
  return table;
})();

export function decodeBase64ToBytes(base64: string): Uint8Array {
  // Fast path: Android Base64.NO_WRAP emits strictly clean Base64 without whitespace,
  // so avoid allocating a duplicate 1+ MiB string via regex replace unless needed.
  const hasInvalidChars = /[^A-Za-z0-9+/=]/.test(base64);
  const clean = hasInvalidChars ? base64.replace(/[^A-Za-z0-9+/=]/g, '') : base64;
  const len = clean.length;
  if (len === 0) {
    return new Uint8Array(0);
  }

  let padding = 0;
  if (len >= 2 && clean.charCodeAt(len - 1) === 61) {
    padding += 1;
    if (clean.charCodeAt(len - 2) === 61) {
      padding += 1;
    }
  }

  const fullGroups = Math.floor(len / 4);
  const remainder = len % 4;
  let byteLength = fullGroups * 3 - padding;
  if (remainder === 2) {
    byteLength += 1;
  } else if (remainder === 3) {
    byteLength += 2;
  }
  if (byteLength <= 0) {
    return new Uint8Array(0);
  }

  const bytes = new Uint8Array(byteLength);
  let offset = 0;

  for (let i = 0; i < len; i += 4) {
    const code1 = clean.charCodeAt(i);
    const code2 = i + 1 < len ? clean.charCodeAt(i + 1) : 61;
    const code3 = i + 2 < len ? clean.charCodeAt(i + 2) : 61;
    const code4 = i + 3 < len ? clean.charCodeAt(i + 3) : 61;

    const c1 = code1 < 128 ? BASE64_LOOKUP[code1] : -1;
    const c2 = code2 < 128 ? BASE64_LOOKUP[code2] : -1;
    const c3 = code3 === 61 ? -1 : code3 < 128 ? BASE64_LOOKUP[code3] : -1;
    const c4 = code4 === 61 ? -1 : code4 < 128 ? BASE64_LOOKUP[code4] : -1;

    if (c1 < 0 || c2 < 0) break;

    if (offset < byteLength) {
      bytes[offset++] = (c1 << 2) | (c2 >> 4);
    }
    if (c3 >= 0 && offset < byteLength) {
      bytes[offset++] = ((c2 & 0x0f) << 4) | (c3 >> 2);
      if (c4 >= 0 && offset < byteLength) {
        bytes[offset++] = ((c3 & 0x03) << 6) | c4;
      }
    }
  }

  return offset === byteLength ? bytes : bytes.subarray(0, offset);
}

/**
 * Computes the binary SHA-256 hex digest of a local file by streaming it in fixed-size
 * Base64 chunks (`APK_SHA256_CHUNK_BYTES`). This avoids loading 100+ MB APKs into Android
 * JVM / JS heap memory all at once (which causes OutOfMemoryError in FileSystem.readAsStringAsync).
 */
export async function defaultComputeFileSha256(
  fileUri: string,
  chunkSizeBytes: number = APK_SHA256_CHUNK_BYTES,
): Promise<string> {
  if (typeof FileSystem.readAsStringAsync !== 'function') {
    throw new Error('FileSystem.readAsStringAsync is unavailable on this device');
  }
  const encoding =
    FileSystem.EncodingType?.Base64 ?? ('base64' as FileSystem.EncodingType);
  const safeChunkSize = Math.max(64 * 1024, Math.floor(chunkSizeBytes));

  let totalSize: number | null = null;
  if (typeof FileSystem.getInfoAsync === 'function') {
    const info = await FileSystem.getInfoAsync(fileUri, { size: true });
    if (!info.exists) {
      throw new Error('Downloaded APK file does not exist');
    }
    if (typeof info.size === 'number' && Number.isFinite(info.size) && info.size >= 0) {
      totalSize = info.size;
    }
  }

  const hasher = new Sha256Hasher();

  if (totalSize === 0) {
    return hasher.digestHex();
  }

  if (totalSize !== null && totalSize > 0) {
    let position = 0;
    while (position < totalSize) {
      const length = Math.min(safeChunkSize, totalSize - position);
      const chunkBase64 = await FileSystem.readAsStringAsync(fileUri, {
        encoding,
        position,
        length,
      });
      const chunkBytes = decodeBase64ToBytes(chunkBase64);
      if (chunkBytes.byteLength === 0) {
        break;
      }
      hasher.update(chunkBytes);
      position += chunkBytes.byteLength;
      // Stop on EOF (or test mocks returning a fixed payload shorter than reported size).
      if (chunkBytes.byteLength < length) {
        break;
      }
    }
    return hasher.digestHex();
  }

  const base64 = await FileSystem.readAsStringAsync(fileUri, { encoding });
  hasher.update(decodeBase64ToBytes(base64));
  return hasher.digestHex();
}

/**
 * Downloads an APK update to cache storage and verifies its SHA-256 digest fail-closed.
 * Rejects before downloading when `evaluation.expectedSha256` is missing or malformed,
 * and deletes the downloaded file immediately if checksum verification fails.
 */
export async function downloadAndVerifyApk(
  evaluation: UpdateEvaluation,
  deps: ApkDownloadDeps = {},
): Promise<ApkDownloadResult> {
  if (!evaluation.updateAvailable || !evaluation.downloadUrl) {
    return { ok: false, reason: 'update_unavailable' };
  }
  if (!isValidHttpsUrl(evaluation.downloadUrl)) {
    return { ok: false, reason: 'insecure_download_url' };
  }

  const expectedSha256 = evaluation.expectedSha256?.trim().toLowerCase() ?? '';
  if (!expectedSha256) {
    return { ok: false, reason: 'missing_checksum', expectedSha256: null };
  }
  if (!isValidSha256Hex(expectedSha256)) {
    return { ok: false, reason: 'invalid_checksum', expectedSha256 };
  }

  const deleteFn = deps.deleteAsync ?? FileSystem.deleteAsync;
  const computeShaFn = deps.computeFileSha256 ?? defaultComputeFileSha256;

  // Prefer persistent app-private documentDirectory/orin-updates/ so Android's cache cleaner
  // cannot evict the verified APK while the user toggles "Install unknown apps" in Settings.
  let normalizedDir: string;
  if (deps.cacheDirectory !== undefined && deps.cacheDirectory !== null) {
    normalizedDir = deps.cacheDirectory.endsWith('/')
      ? deps.cacheDirectory
      : `${deps.cacheDirectory}/`;
  } else if (FileSystem.documentDirectory) {
    const docBase = FileSystem.documentDirectory.endsWith('/')
      ? FileSystem.documentDirectory
      : `${FileSystem.documentDirectory}/`;
    normalizedDir = `${docBase}orin-updates/`;
    try {
      await FileSystem.makeDirectoryAsync?.(normalizedDir, { intermediates: true });
      // Remove stale APKs from previous updates to avoid wasting storage.
      if (typeof FileSystem.readDirectoryAsync === 'function') {
        const entries = await FileSystem.readDirectoryAsync(normalizedDir);
        for (const entry of entries) {
          if (entry.endsWith('.apk')) {
            await deleteFn(`${normalizedDir}${entry}`, { idempotent: true }).catch(() => undefined);
          }
        }
      }
    } catch {
      // Fall back to cacheDirectory if creating updates subdirectory fails.
      const fallbackDir = FileSystem.cacheDirectory ?? FileSystem.documentDirectory ?? '';
      normalizedDir = fallbackDir.endsWith('/') ? fallbackDir : `${fallbackDir}/`;
    }
  } else {
    const cacheDir = FileSystem.cacheDirectory ?? '';
    normalizedDir = cacheDir.endsWith('/') ? cacheDir : `${cacheDir}/`;
  }

  const safeVersion = evaluation.latestVersion.replace(/[^0-9A-Za-z._-]/g, '_');
  const targetUri = `${normalizedDir}orin-pulse-${safeVersion}.apk`;

  let downloadedUri = targetUri;
  deps.onProgress?.({ phase: 'downloading', ratio: 0 });
  try {
    let result: { readonly uri: string; readonly status: number } | null = null;
    if (!deps.downloadAsync && typeof FileSystem.createDownloadResumable === 'function') {
      const resumable = FileSystem.createDownloadResumable(
        evaluation.downloadUrl,
        targetUri,
        {},
        (progressEvent) => {
          const total = progressEvent.totalBytesExpectedToWrite;
          const ratio =
            typeof total === 'number' && total > 0
              ? Math.max(0, Math.min(1, progressEvent.totalBytesWritten / total))
              : null;
          deps.onProgress?.({ phase: 'downloading', ratio });
        },
      );
      const resumableResult = await resumable.downloadAsync();
      if (resumableResult) {
        result = { uri: resumableResult.uri, status: resumableResult.status };
      }
    } else {
      const downloadFn = deps.downloadAsync ?? FileSystem.downloadAsync;
      result = await downloadFn(evaluation.downloadUrl, targetUri);
    }

    if (!result || result.status < 200 || result.status >= 300) {
      await deleteFn(targetUri, { idempotent: true }).catch(() => undefined);
      return { ok: false, reason: 'download_failed' };
    }
    downloadedUri = result.uri || targetUri;
  } catch {
    await deleteFn(targetUri, { idempotent: true }).catch(() => undefined);
    return { ok: false, reason: 'download_failed' };
  }

  deps.onProgress?.({ phase: 'verifying', ratio: null });
  try {
    const actualSha256 = (await computeShaFn(downloadedUri)).trim().toLowerCase();
    if (!verifyApkSha256(actualSha256, expectedSha256)) {
      await deleteFn(downloadedUri, { idempotent: true }).catch(() => undefined);
      return {
        ok: false,
        reason: 'checksum_mismatch',
        expectedSha256,
        actualSha256,
      };
    }
    return { ok: true, fileUri: downloadedUri, sha256: actualSha256 };
  } catch {
    await deleteFn(downloadedUri, { idempotent: true }).catch(() => undefined);
    return {
      ok: false,
      reason: 'checksum_mismatch',
      expectedSha256,
      actualSha256: null,
    };
  }
}

/**
 * Launches Android's native PackageInstaller for a locally downloaded, SHA-256-verified APK.
 * Uses `expo-intent-launcher` with `FLAG_GRANT_READ_URI_PERMISSION` and MIME type
 * `application/vnd.android.package-archive` (which `Linking.openURL(contentUri)` cannot pass),
 * allowing seamless in-place updates over the existing app without uninstalling.
 */
export async function installVerifiedApk(
  fileUri: string,
  deps: ApkInstallDeps = {},
): Promise<ApkInstallResult> {
  const os = deps.platformOs ?? Platform.OS;
  if (os !== 'android') {
    return { ok: false, reason: 'unsupported_platform' };
  }

  const getContentUri = deps.getContentUriAsync ?? FileSystem.getContentUriAsync;
  const startActivity = deps.startActivityAsync ?? IntentLauncher.startActivityAsync;

  let contentUri: string;
  try {
    contentUri = await getContentUri(fileUri);
    if (!contentUri || !contentUri.startsWith('content://')) {
      return {
        ok: false,
        reason: 'content_uri_failed',
        errorMessage: 'Expected a content:// URI from FileSystem.getContentUriAsync',
      };
    }
  } catch (err) {
    return {
      ok: false,
      reason: 'content_uri_failed',
      errorMessage: err instanceof Error ? err.message : String(err),
    };
  }

  const intentParams: IntentLauncher.IntentLauncherParams = {
    data: contentUri,
    type: ANDROID_APK_MIME_TYPE,
    flags: ANDROID_FLAG_GRANT_READ_URI_PERMISSION,
  };

  try {
    const res = await startActivity(ANDROID_ACTION_VIEW, intentParams);
    return {
      ok: true,
      contentUri,
      resultCode: typeof res?.resultCode === 'number' ? res.resultCode : 0,
    };
  } catch (viewErr) {
    // Fallback to ACTION_INSTALL_PACKAGE for OEMs that prefer the explicit install action.
    try {
      const res = await startActivity(ANDROID_ACTION_INSTALL_PACKAGE, intentParams);
      return {
        ok: true,
        contentUri,
        resultCode: typeof res?.resultCode === 'number' ? res.resultCode : 0,
      };
    } catch (installErr) {
      const message =
        installErr instanceof Error
          ? installErr.message
          : viewErr instanceof Error
            ? viewErr.message
            : String(installErr);
      return {
        ok: false,
        reason: 'install_intent_failed',
        errorMessage: message,
      };
    }
  }
}

/**
 * Opens Android's "Install unknown apps" settings page directly for Orin Pulse so the user
 * can grant REQUEST_INSTALL_PACKAGES and immediately install the verified APK.
 */
export async function openInstallUnknownAppsSettings(
  packageName: string = ORIN_ANDROID_PACKAGE_NAME,
  deps: Pick<ApkInstallDeps, 'startActivityAsync' | 'platformOs'> = {},
): Promise<boolean> {
  const os = deps.platformOs ?? Platform.OS;
  if (os !== 'android') {
    return false;
  }
  const startActivity = deps.startActivityAsync ?? IntentLauncher.startActivityAsync;
  try {
    await startActivity(ANDROID_ACTION_MANAGE_UNKNOWN_APP_SOURCES, {
      data: `package:${packageName}`,
    });
    return true;
  } catch {
    try {
      if (typeof Linking.openSettings === 'function') {
        await Linking.openSettings();
        return true;
      }
    } catch {
      // Ignore settings fallback error.
    }
    return false;
  }
}
