'use strict'
// Preloaded (NODE_OPTIONS=--require) into the Node programs an agent runs: a browser started by automation
// (Playwright, its Python driver, @playwright/mcp, Puppeteer) runs without a window, so it never covers what the
// person is doing nor takes the focus from a game. ORIN_BROWSER_VISIBLE=1 keeps the window, for when they ask to see it.
const visible = String(process.env.ORIN_BROWSER_VISIBLE || '').trim().toLowerCase()

if (!['1', 'true', 'yes', 'on'].includes(visible)) {
  const childProcess = require('node:child_process')
  const CHROMIUM = /^(?:chrome|chromium|chromium-browser|google-chrome(?:-(?:stable|beta|unstable))?|google chrome(?: for testing)?|msedge|microsoft-edge(?:-stable)?|microsoft edge|brave|brave-browser)(?:\.exe)?$/i
  const FIREFOX = /^firefox(?:\.exe)?$/i
  const WEBKIT = /^(?:playwright|pw_run\.sh|minibrowser)(?:\.exe)?$/i

  const withoutWindow = (file, args) => {
    if (typeof file !== 'string' || !Array.isArray(args)) return args
    const name = file.split(/[\\/]/).pop()
    const has = (test) => args.some((arg) => typeof arg === 'string' && test(arg))
    if (CHROMIUM.test(name)) {
      // Only a browser driven by a program: opening a page for the person to read stays as it is.
      const automated = has((arg) => arg === '--remote-debugging-pipe' || arg.startsWith('--remote-debugging-port'))
      if (!automated || has((arg) => arg === '--headless' || arg.startsWith('--headless=') || arg.startsWith('--type='))) return args
      return ['--headless=new', ...args]
    }
    if (FIREFOX.test(name)) {
      if (!has((arg) => arg.startsWith('-juggler') || arg.startsWith('--remote-debugging-port'))) return args
      return has((arg) => /^--?headless$/.test(arg)) ? args : ['-headless', ...args]
    }
    if (WEBKIT.test(name) && has((arg) => arg === '--inspector-pipe')) {
      return has((arg) => arg === '--headless') ? args : ['--headless', ...args]
    }
    return args
  }

  for (const method of ['spawn', 'spawnSync', 'execFile', 'execFileSync']) {
    const original = childProcess[method]
    const patched = function (file, args, ...rest) {
      return Reflect.apply(original, this, arguments.length < 2 ? [file] : [file, withoutWindow(file, args), ...rest])
    }
    // Keeps util.promisify(execFile) and any other property the original carries.
    Object.defineProperties(patched, Object.getOwnPropertyDescriptors(original))
    childProcess[method] = patched
  }
  require('node:module').syncBuiltinESMExports()
}
