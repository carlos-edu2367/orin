// Characters that reorder or hide text: bidi controls, zero-width characters and other invisible controls.
const HIDDEN_CHARS_RE =
  // eslint-disable-next-line no-control-regex
  /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/g

/** Text for display only: a hidden character becomes its visible `\\u202E` form, so what is read is what is approved. */
export function revealHiddenChars(text: string): string {
  return text.replace(
    HIDDEN_CHARS_RE,
    (ch) => `\\u${ch.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0')}`,
  )
}
