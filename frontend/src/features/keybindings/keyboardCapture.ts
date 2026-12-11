/**
 * Guard for surfaces (such as the embedded Orin PC noVNC viewport) that capture
 * keyboard input and must not trigger Orin's global window/document shortcuts.
 */
export const KEYBOARD_CAPTURE_SELECTOR = '[data-orin-pc-keyboard-capture="true"]'

export function isInsideKeyboardCaptureSurface(node: EventTarget | null): boolean {
  if (typeof Element !== 'undefined' && node instanceof Element) {
    return node.closest(KEYBOARD_CAPTURE_SELECTOR) !== null
  }
  return false
}

export function isKeyboardCaptureEvent(event: Pick<Event, 'target'>): boolean {
  if (isInsideKeyboardCaptureSurface(event.target)) return true
  if (typeof document !== 'undefined' && isInsideKeyboardCaptureSurface(document.activeElement)) {
    return true
  }
  return false
}
