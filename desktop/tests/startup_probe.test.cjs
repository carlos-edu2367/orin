'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const http = require('node:http')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

const {
  DEFAULT_ORIN_URL,
  SERVICE_ORDER,
  buildReadySnapshot,
  collectCandidateUrls,
  discoverRunningServer,
  ensureStatusServices,
  isSplashFrameUrl,
  probeOrinServer,
  resolveDefaultRunDir,
  resolveStatusFilePath,
  shouldLifecycleActOnStatus,
  shouldProbeExistingServer,
} = require('../electron/startup_probe.cjs')

function startServer(handler) {
  return new Promise((resolve, reject) => {
    const server = http.createServer(handler)
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      resolve({
        server,
        url: `http://127.0.0.1:${address.port}`,
        close: () => new Promise((done) => server.close(() => done())),
      })
    })
  })
}

test('resolveDefaultRunDir respects ORIN_RUN_DIR, ORIN_HOME, and platform defaults', () => {
  assert.equal(
    resolveDefaultRunDir({ env: { ORIN_RUN_DIR: '/custom/run' }, isPackaged: true }),
    path.resolve('/custom/run'),
  )
  assert.equal(
    resolveDefaultRunDir({ env: { ORIN_HOME: '/custom/home' }, isPackaged: true }),
    path.join(path.resolve('/custom/home'), 'run'),
  )
  assert.equal(
    resolveDefaultRunDir({
      env: { LOCALAPPDATA: 'C:\\Users\\demo\\AppData\\Local' },
      platform: 'win32',
      isPackaged: true,
    }),
    path.join('C:\\Users\\demo\\AppData\\Local', 'Orin', 'run'),
  )
  assert.equal(
    resolveDefaultRunDir({
      env: { XDG_DATA_HOME: '/home/demo/.local/share' },
      platform: 'linux',
      isPackaged: true,
    }),
    path.join('/home/demo/.local/share', 'orin', 'run'),
  )
})

test('resolveStatusFilePath marks explicit vs inferred status path', () => {
  const explicit = resolveStatusFilePath('/tmp/orin/run/custom.json', { isPackaged: true })
  assert.equal(explicit.explicit, true)
  assert.equal(explicit.path, path.resolve('/tmp/orin/run/custom.json'))
  assert.equal(explicit.runDir, path.dirname(path.resolve('/tmp/orin/run/custom.json')))

  const inferred = resolveStatusFilePath(null, { env: { ORIN_RUN_DIR: '/tmp/orin/run' }, isPackaged: true })
  assert.equal(inferred.explicit, false)
  assert.equal(inferred.path, path.join(path.resolve('/tmp/orin/run'), 'desktop-startup.json'))
})

test('isSplashFrameUrl handles Windows drive-letter casing and rejects foreign URLs', () => {
  const splashPath = path.resolve(__dirname, '..', 'electron', 'splash.html')
  const canonicalUrl = pathToFileURL(splashPath).href
  assert.equal(isSplashFrameUrl(canonicalUrl, splashPath, 'win32'), true)
  assert.equal(isSplashFrameUrl(`${canonicalUrl}?reopen=1`, splashPath, 'win32'), true)

  const lowerDrive = canonicalUrl.replace(/^file:\/\/\/([A-Z]):/, (_m, d) => `file:///${d.toLowerCase()}:`)
  assert.equal(isSplashFrameUrl(lowerDrive, splashPath, 'win32'), true)
  assert.equal(isSplashFrameUrl('http://127.0.0.1:49200/', splashPath, 'win32'), false)
  assert.equal(isSplashFrameUrl('file:///etc/passwd', splashPath, 'win32'), false)
})

test('probeOrinServer verifies real Orin /healthz + /readyz and rejects unrelated services', async () => {
  const orinSrv = await startServer((req, res) => {
    if (req.url === '/healthz') {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ status: 'ok' }))
      return
    }
    if (req.url === '/readyz') {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ status: 'ready' }))
      return
    }
    res.writeHead(404)
    res.end()
  })

  const nonOrinSrv = await startServer((req, res) => {
    if (req.url === '/healthz') {
      res.writeHead(200, { 'content-type': 'text/plain' })
      res.end('ok')
      return
    }
    res.writeHead(200, { 'content-type': 'text/html' })
    res.end('<html><body>unrelated app</body></html>')
  })

  const htmlFallbackSrv = await startServer((req, res) => {
    if (req.url === '/healthz') {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ status: 'ok' }))
      return
    }
    if (req.url === '/readyz') {
      res.writeHead(404)
      res.end()
      return
    }
    res.writeHead(200, { 'content-type': 'text/html' })
    res.end('<!doctype html><html><body><div id="root"></div></body></html>')
  })

  try {
    assert.equal(await probeOrinServer(orinSrv.url), true)
    assert.equal(await probeOrinServer(nonOrinSrv.url), false)
    assert.equal(await probeOrinServer(htmlFallbackSrv.url), true)
    assert.equal(await probeOrinServer('https://evil.example/'), false)

    const discovered = await discoverRunningServer({
      status: { url: nonOrinSrv.url },
      instance: { url: orinSrv.url },
      includeDefaultPort: false,
    })
    assert.equal(discovered, orinSrv.url)
  } finally {
    await Promise.all([orinSrv.close(), nonOrinSrv.close(), htmlFallbackSrv.close()])
  }
})

test('collectCandidateUrls deduplicates loopback origins and ignores non-loopback entries', () => {
  assert.deepEqual(
    collectCandidateUrls({
      status: { url: 'http://127.0.0.1:49201/chat' },
      instance: { url: 'http://127.0.0.1:49201/' },
      includeDefaultPort: true,
    }),
    ['http://127.0.0.1:49201', DEFAULT_ORIN_URL],
  )
  assert.deepEqual(
    collectCandidateUrls({
      status: { url: 'https://example.com' },
      instance: { url: 'http://localhost:49200' },
      includeDefaultPort: false,
    }),
    [],
  )
})

test('shouldProbeExistingServer detects residual states and avoids probing healthy explicit startups', () => {
  const launchAt = 100_000
  const freshTs = new Date(launchAt + 500).toISOString()
  const oldTs = new Date(launchAt - 10_000).toISOString()

  assert.equal(shouldProbeExistingServer({ status: null, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'ready', url: DEFAULT_ORIN_URL, updated_at: freshTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), false)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'starting', updated_at: freshTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), false)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'starting', updated_at: oldTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'starting', updated_at: freshTs }, hasExplicitStatusFile: true, nowMs: launchAt + 6000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'stopped', updated_at: oldTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'error', updated_at: oldTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'error', updated_at: freshTs }, hasExplicitStatusFile: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), false)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'ready', url: DEFAULT_ORIN_URL, updated_at: freshTs }, hasExplicitStatusFile: false, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'starting', updated_at: freshTs }, hasExplicitStatusFile: false, bootstrappedLauncher: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), false)
  assert.equal(shouldProbeExistingServer({ status: { mode: 'ready', url: DEFAULT_ORIN_URL, updated_at: freshTs }, hasExplicitStatusFile: true, loadFailedRecently: true, nowMs: launchAt + 1000, processStartedAtMs: launchAt }), true)
})

test('shouldLifecycleActOnStatus ignores residual stopped/error snapshot when attached to existing server', () => {
  const residualTs = '2026-12-15T10:00:00.000Z'
  const newerTs = '2026-12-16T12:00:00.000Z'

  assert.equal(
    shouldLifecycleActOnStatus(
      { mode: 'stopped', updated_at: residualTs },
      { attachedToExistingServer: true, baselineStatusUpdatedAt: residualTs },
    ),
    'ignore',
  )
  assert.equal(
    shouldLifecycleActOnStatus(
      { mode: 'stopped', updated_at: newerTs },
      { attachedToExistingServer: true, baselineStatusUpdatedAt: residualTs },
    ),
    'stopped',
  )
  assert.equal(
    shouldLifecycleActOnStatus(
      { mode: 'stopped', updated_at: residualTs },
      { attachedToExistingServer: false, baselineStatusUpdatedAt: residualTs },
    ),
    'stopped',
  )
})

test('buildReadySnapshot and ensureStatusServices produce complete service entries', () => {
  const snap = buildReadySnapshot('http://127.0.0.1:49205', { runDir: '/tmp/orin/run', attachedExisting: true })
  assert.equal(snap.mode, 'ready')
  assert.equal(snap.url, 'http://127.0.0.1:49205')
  assert.equal(snap.attached_existing, true)
  assert.deepEqual(Object.keys(snap.services), SERVICE_ORDER)

  const normalized = ensureStatusServices({ mode: 'ready', url: 'http://127.0.0.1:49200' })
  assert.deepEqual(Object.keys(normalized.services), SERVICE_ORDER)
  assert.equal(normalized.services.backend.state, 'ready')
})
