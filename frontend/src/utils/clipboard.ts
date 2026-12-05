/**
 * Reliable cross-surface clipboard write helper for Orin Desktop (Electron) and Web.
 *
 * Resolution order:
 * 1. Native Electron IPC (`window.orinDesktop.writeClipboard`) — bypasses Chromium gesture/focus limits.
 * 2. Async Clipboard API (`navigator.clipboard.writeText`).
 * 3. Legacy `document.execCommand('copy')` fallback using an offscreen `<textarea>`.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof window !== 'undefined' && typeof window.orinDesktop?.writeClipboard === 'function') {
    try {
      const ok = await window.orinDesktop.writeClipboard(text)
      if (ok) return true
    } catch {
      // Fall through to browser APIs
    }
  }

  if (
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fall through to execCommand fallback
    }
  }

  if (typeof document !== 'undefined' && document.body && typeof document.execCommand === 'function') {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.top = '-9999px'
    textarea.style.left = '-9999px'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    try {
      textarea.focus()
      textarea.select()
      textarea.setSelectionRange(0, textarea.value.length)
      return document.execCommand('copy')
    } catch {
      return false
    } finally {
      document.body.removeChild(textarea)
      previousFocus?.focus?.()
    }
  }

  return false
}

/**
 * Throws when clipboard copy fails, matching `navigator.clipboard.writeText` error semantics.
 */
export async function writeTextToClipboard(text: string): Promise<void> {
  const ok = await copyTextToClipboard(text)
  if (!ok) {
    throw new Error('Clipboard write failed')
  }
}
