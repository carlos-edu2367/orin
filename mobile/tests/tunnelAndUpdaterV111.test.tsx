import React from 'react';
import { Linking } from 'react-native';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  ANDROID_ACTION_INSTALL_PACKAGE,
  ANDROID_ACTION_MANAGE_UNKNOWN_APP_SOURCES,
  ANDROID_ACTION_VIEW,
  ANDROID_APK_MIME_TYPE,
  ANDROID_FLAG_GRANT_READ_URI_PERMISSION,
  installVerifiedApk,
  openInstallUnknownAppsSettings,
  ORIN_ANDROID_PACKAGE_NAME,
} from '../src/api/apkUpdater';
import { OrinApiError, type MobileCompatibilityResponse } from '../src/api/types';
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import { UpdateBannerCard } from '../src/components/UpdateBannerCard';
import { I18nProvider } from '../src/i18n';
import { OnboardingConnectScreen } from '../src/screens/OnboardingConnectScreen';
import { AccountsProvider } from '../src/state/AccountsContext';
import { ThemeProvider } from '../src/theme/ThemeContext';
import { applyOrinAndroidManifest } from '../plugins/withOrinAndroidRelease';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const TestRenderer = require('react-test-renderer') as {
  create(el: React.ReactElement): {
    root: {
      find(pred: (n: any) => boolean): any;
      findAll(pred: (n: any) => boolean): any[];
    };
    unmount(): void;
  };
  act(cb: () => void | Promise<void>): Promise<void> | void;
};

const VALID_SHA = 'a'.repeat(64);

const SAMPLE_COMPAT: MobileCompatibilityResponse = {
  server_version: '1.1.1',
  server_id_hash: 'srv_tunnel_hash',
  min_apk_version: '1.0.0',
  latest_apk_version: '1.1.1',
  apk_download_url:
    'https://github.com/carlos-edu2367/orin/releases/download/v1.1.1/orin-pulse-v1.1.1-universal.apk',
  sha256: VALID_SHA,
  supported_push_modes: ['direct_sse'],
};

function wrapProviders(child: React.ReactElement): React.ReactElement {
  const queryClient = new QueryClient();
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <I18nProvider initialLocale="pt-BR">
          <AccountsProvider queryClient={queryClient}>{child}</AccountsProvider>
        </I18nProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

describe('v1.1.1 fixes: Cloudflare tunnel onboarding & native Android APK in-place updates', () => {
  it('connects when pasting a bare *.trycloudflare.com domain without https:// and retries transient tunnel 530 errors', async () => {
    let healthCalls = 0;
    const requestedUrls: string[] = [];

    const createClient = (serverUrl: string) =>
      new OrinMobileClient({
        serverUrl,
        fetchImpl: async (url) => {
          requestedUrls.push(url);
          if (url.endsWith('/healthz')) {
            healthCalls += 1;
            if (healthCalls <= 2) {
              return new Response('Tunnel warming up', { status: 530 });
            }
            return new Response(JSON.stringify({ status: 'ok' }), { status: 200 });
          }
          if (url.endsWith('/v1/mobile/compatibility')) {
            return new Response(JSON.stringify(SAMPLE_COMPAT), { status: 200 });
          }
          return new Response('{}', { status: 404 });
        },
      });

    let renderer: ReturnType<typeof TestRenderer.create>;
    await TestRenderer.act(async () => {
      renderer = TestRenderer.create(
        wrapProviders(
          <OnboardingConnectScreen
            createClient={createClient}
            probeRetryDelaysMs={[0, 0, 0]}
          />,
        ),
      );
    });

    const pasteInput = renderer!.root.find(
      (n) => n.props?.testID === 'onboarding-paste-qr-input',
    );
    await TestRenderer.act(async () => {
      pasteInput.props.onChangeText('together-geometry-recognised-webster.trycloudflare.com');
    });

    const submitBtn = renderer!.root.find(
      (n) => n.props?.testID === 'onboarding-paste-qr-submit',
    );
    await TestRenderer.act(async () => {
      await submitBtn.props.onPress();
    });

    expect(healthCalls).toBe(3);
    expect(requestedUrls[0]).toBe(
      'https://together-geometry-recognised-webster.trycloudflare.com/healthz',
    );
    const manualServerInput = renderer!.root.find(
      (n) => n.props?.testID === 'manual-server-url-input',
    );
    expect(manualServerInput.props.value).toBe(
      'https://together-geometry-recognised-webster.trycloudflare.com',
    );
    const manualUserInput = renderer!.root.find(
      (n) => n.props?.testID === 'manual-username-input',
    );
    expect(manualUserInput.props.value).toBe('local');

    renderer!.unmount();
  });

  it('recovers automatically when user pastes a browser subpath like https://xxx.trycloudflare.com/settings', async () => {
    const requestedUrls: string[] = [];

    const createClient = (serverUrl: string) =>
      new OrinMobileClient({
        serverUrl,
        fetchImpl: async (url) => {
          requestedUrls.push(url);
          if (url === 'https://demo-tunnel.trycloudflare.com/settings/healthz') {
            return new Response(JSON.stringify({ detail: 'Not Found' }), { status: 404 });
          }
          if (url === 'https://demo-tunnel.trycloudflare.com/healthz') {
            return new Response(JSON.stringify({ status: 'ok' }), { status: 200 });
          }
          if (url === 'https://demo-tunnel.trycloudflare.com/v1/mobile/compatibility') {
            return new Response(JSON.stringify(SAMPLE_COMPAT), { status: 200 });
          }
          return new Response('{}', { status: 404 });
        },
      });

    let renderer: ReturnType<typeof TestRenderer.create>;
    await TestRenderer.act(async () => {
      renderer = TestRenderer.create(
        wrapProviders(
          <OnboardingConnectScreen createClient={createClient} probeRetryDelaysMs={[0]} />,
        ),
      );
    });

    const pasteInput = renderer!.root.find(
      (n) => n.props?.testID === 'onboarding-paste-qr-input',
    );
    await TestRenderer.act(async () => {
      pasteInput.props.onChangeText('https://demo-tunnel.trycloudflare.com/settings');
    });

    const submitBtn = renderer!.root.find(
      (n) => n.props?.testID === 'onboarding-paste-qr-submit',
    );
    await TestRenderer.act(async () => {
      await submitBtn.props.onPress();
    });

    expect(requestedUrls).toContain('https://demo-tunnel.trycloudflare.com/settings/healthz');
    expect(requestedUrls).toContain('https://demo-tunnel.trycloudflare.com/healthz');
    const manualServerInput = renderer!.root.find(
      (n) => n.props?.testID === 'manual-server-url-input',
    );
    expect(manualServerInput.props.value).toBe('https://demo-tunnel.trycloudflare.com');

    renderer!.unmount();
  });

  it('shows invalid credentials error (not unreachable server) on 401 during manual login', async () => {
    const createClient = (serverUrl: string) =>
      new OrinMobileClient({
        serverUrl,
        fetchImpl: async (url) => {
          if (url.endsWith('/healthz')) {
            return new Response(JSON.stringify({ status: 'ok' }), { status: 200 });
          }
          if (url.endsWith('/v1/mobile/compatibility')) {
            return new Response(JSON.stringify(SAMPLE_COMPAT), { status: 200 });
          }
          if (url.endsWith('/v1/auth/devices/pair')) {
            return new Response(
              JSON.stringify({
                error: { code: 'invalid_credentials', category: 'AUTHENTICATION' },
              }),
              { status: 401 },
            );
          }
          return new Response('{}', { status: 404 });
        },
      });

    let renderer: ReturnType<typeof TestRenderer.create>;
    await TestRenderer.act(async () => {
      renderer = TestRenderer.create(
        wrapProviders(
          <OnboardingConnectScreen createClient={createClient} probeRetryDelaysMs={[0]} />,
        ),
      );
    });

    const manualBtn = renderer!.root.find((n) => n.props?.testID === 'onboarding-manual-button');
    await TestRenderer.act(async () => {
      manualBtn.props.onPress();
    });

    await TestRenderer.act(async () => {
      renderer!.root
        .find((n) => n.props?.testID === 'manual-server-url-input')
        .props.onChangeText('demo-tunnel.trycloudflare.com');
      renderer!.root
        .find((n) => n.props?.testID === 'manual-username-input')
        .props.onChangeText('local');
      renderer!.root
        .find((n) => n.props?.testID === 'manual-password-input')
        .props.onChangeText('wrong-password');
    });

    await TestRenderer.act(async () => {
      await renderer!.root
        .find((n) => n.props?.testID === 'manual-connect-submit')
        .props.onPress();
    });

    const errorBanner = renderer!.root.find((n) => n.props?.testID === 'onboarding-error-banner');
    const errorTexts = errorBanner
      .findAll((n: any) => typeof n.props?.children === 'string')
      .map((n: any) => n.props.children)
      .join(' ');
    expect(errorTexts).toMatch(/Usuário ou senha incorretos/i);
    expect(errorTexts).not.toMatch(/Não foi possível alcançar/i);

    renderer!.unmount();
  });

  it('launches Android PackageInstaller via IntentLauncher with FLAG_GRANT_READ_URI_PERMISSION and APK MIME type', async () => {
    const startActivity = jest.fn(async () => ({ resultCode: -1 }));
    const getContentUri = jest.fn(
      async (uri: string) =>
        uri.replace(/^file:\/\/\//, 'content://dev.orin.pulse.FileSystemFileProvider/'),
    );

    const res = await installVerifiedApk('file:///data/user/0/dev.orin.pulse/files/orin-updates/orin-pulse-1.1.1.apk', {
      platformOs: 'android',
      getContentUriAsync: getContentUri,
      startActivityAsync: startActivity,
    });

    expect(res.ok).toBe(true);
    expect(startActivity).toHaveBeenCalledTimes(1);
    expect(startActivity).toHaveBeenCalledWith(ANDROID_ACTION_VIEW, {
      data: 'content://dev.orin.pulse.FileSystemFileProvider/data/user/0/dev.orin.pulse/files/orin-updates/orin-pulse-1.1.1.apk',
      type: ANDROID_APK_MIME_TYPE,
      flags: ANDROID_FLAG_GRANT_READ_URI_PERMISSION,
    });
  });

  it('falls back to ACTION_INSTALL_PACKAGE when ACTION_VIEW throws and opens unknown sources settings', async () => {
    const startActivity = jest
      .fn()
      .mockRejectedValueOnce(new Error('No activity for VIEW'))
      .mockResolvedValueOnce({ resultCode: -1 });

    const res = await installVerifiedApk('file:///mock/documents/orin-updates/orin-pulse-1.1.1.apk', {
      platformOs: 'android',
      getContentUriAsync: async () => 'content://dev.orin.pulse.FileSystemFileProvider/orin-pulse-1.1.1.apk',
      startActivityAsync: startActivity,
    });

    expect(res.ok).toBe(true);
    expect(startActivity).toHaveBeenNthCalledWith(2, ANDROID_ACTION_INSTALL_PACKAGE, {
      data: 'content://dev.orin.pulse.FileSystemFileProvider/orin-pulse-1.1.1.apk',
      type: ANDROID_APK_MIME_TYPE,
      flags: ANDROID_FLAG_GRANT_READ_URI_PERMISSION,
    });

    const settingsStart = jest.fn(async () => ({ resultCode: -1 }));
    const opened = await openInstallUnknownAppsSettings(ORIN_ANDROID_PACKAGE_NAME, {
      platformOs: 'android',
      startActivityAsync: settingsStart,
    });
    expect(opened).toBe(true);
    expect(settingsStart).toHaveBeenCalledWith(ANDROID_ACTION_MANAGE_UNKNOWN_APP_SOURCES, {
      data: 'package:dev.orin.pulse',
    });
  });

  it('UpdateBannerCard downloads, verifies SHA-256, invokes native IntentLauncher (never Linking.openURL on content://), and reuses verified APK on retry', async () => {
    const linkingSpy = jest.spyOn(Linking, 'openURL').mockResolvedValue(undefined as never);
    const downloadAsync = jest.fn(async (_url: string, target: string) => ({
      uri: target,
      status: 200,
    }));
    const computeFileSha256 = jest.fn(async () => VALID_SHA);
    const startActivityAsync = jest.fn(async () => ({ resultCode: 0 }));
    const getContentUriAsync = jest.fn(
      async () => 'content://dev.orin.pulse.FileSystemFileProvider/orin-pulse-1.1.1.apk',
    );

    let renderer: ReturnType<typeof TestRenderer.create>;
    await TestRenderer.act(async () => {
      renderer = TestRenderer.create(
        wrapProviders(
          <UpdateBannerCard
            currentVersion="1.1.0"
            compatibility={SAMPLE_COMPAT}
            downloadDeps={{
              downloadAsync,
              computeFileSha256,
              startActivityAsync,
              getContentUriAsync,
              platformOs: 'android',
            }}
          />,
        ),
      );
    });

    const actionBtn = renderer!.root.find((n) => n.props?.testID === 'update-banner-action');
    await TestRenderer.act(async () => {
      await actionBtn.props.onPress();
    });

    expect(downloadAsync).toHaveBeenCalledTimes(1);
    expect(computeFileSha256).toHaveBeenCalledTimes(1);
    expect(startActivityAsync).toHaveBeenCalledTimes(1);
    expect(linkingSpy).not.toHaveBeenCalled();

    // Tapping again should immediately re-launch the verified APK without downloading again
    await TestRenderer.act(async () => {
      await renderer!.root.find((n) => n.props?.testID === 'update-banner-action').props.onPress();
    });
    expect(downloadAsync).toHaveBeenCalledTimes(1);
    expect(startActivityAsync).toHaveBeenCalledTimes(2);

    // Permission settings button is visible and opens MANAGE_UNKNOWN_APP_SOURCES
    const settingsBtn = renderer!.root.find(
      (n) => n.props?.testID === 'update-banner-open-settings',
    );
    await TestRenderer.act(async () => {
      await settingsBtn.props.onPress();
    });
    expect(startActivityAsync).toHaveBeenCalledWith(ANDROID_ACTION_MANAGE_UNKNOWN_APP_SOURCES, {
      data: 'package:dev.orin.pulse',
    });

    linkingSpy.mockRestore();
    renderer!.unmount();
  });

  it('adds Android 11+ APK package-installer <queries> idempotently in applyOrinAndroidManifest', () => {
    const manifest: Record<string, any> = {
      manifest: {
        application: [{ $: { 'android:name': '.MainApplication' } }],
      },
    };
    const once = applyOrinAndroidManifest(manifest);
    const twice = applyOrinAndroidManifest(once);
    const intents = twice.manifest.queries[0].intent;
    expect(intents).toHaveLength(2);
    expect(
      intents.some(
        (i: any) =>
          i.action?.[0]?.$?.['android:name'] === 'android.intent.action.VIEW' &&
          i.data?.[0]?.$?.['android:mimeType'] === 'application/vnd.android.package-archive',
      ),
    ).toBe(true);
    expect(
      intents.some(
        (i: any) =>
          i.action?.[0]?.$?.['android:name'] === 'android.intent.action.INSTALL_PACKAGE',
      ),
    ).toBe(true);
    // Keep unused import check satisfied cleanly
    expect(new OrinApiError('x', { status: 530 }).status).toBe(530);
  });
});
