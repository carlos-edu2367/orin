export const BUILTIN_THEMES = ['dark', 'carbon', 'midnight', 'forest', 'light']
export const BUILTIN_ACCENTS = ['violet', 'sapphire', 'emerald', 'amber', 'rose', 'mono']
export const GLASS_INTENSITIES = ['subtle', 'standard', 'vivid']

/**
 * Returns the React-DOM bucket key for a combination. Within the same bucket,
 * React renders identical DOM and HTML attribute switching is 100% equivalent to reload.
 * Only transitions across `light` vs non-light (sidebar theme button glyph) or `ambient`
 * (Home ambient glow node) require re-syncing React state.
 *
 * @param {MatrixCombination} combo
 * @returns {string}
 */
export function getReactBucket(combo) {
  const themeGroup =
    combo.resolvedTheme === 'light'
      ? 'light'
      : combo.resolvedTheme === 'carbon'
        ? 'carbon'
        : 'dark'
  return `${themeGroup}:${combo.ambient}`
}

/**
 * Sorts combinations grouped by React bucket (starting with `dark:on`) so in-place
 * switching runs with the minimum number of page mounts (at most 5 mounts for 41 combos).
 *
 * @param {MatrixCombination[]} combos
 * @returns {MatrixCombination[]}
 */
export function orderByReactBucket(combos) {
  const bucketOrder = ['dark:on', 'carbon:on', 'light:on', 'dark:off', 'carbon:off', 'light:off']
  return [...combos].sort((a, b) => {
    const ba = bucketOrder.indexOf(getReactBucket(a))
    const bb = bucketOrder.indexOf(getReactBucket(b))
    if (ba !== bb) return ba - bb
    // Keep 1440px before 900px inside each bucket to minimize viewport resizes
    if (a.width !== b.width) return b.width - a.width
    return 0
  })
}

/**
 * @typedef {Object} MatrixCombination
 * @property {string} id
 * @property {string} themePreference
 * @property {string} resolvedTheme
 * @property {string} accent
 * @property {'subtle' | 'standard' | 'vivid'} glass
 * @property {'on' | 'off'} ambient
 * @property {number} width
 * @property {number} height
 * @property {'dark' | 'light' | null} colorScheme
 * @property {'hover' | 'focus-visible' | 'hover-tree' | 'active-tree' | 'focus-within-tree' | null} interactiveState
 * @property {boolean} [desktop] Electron window rules (`data-desktop="true"`)
 * @property {'standard' | 'enhanced'} [contrast] Chat tool contrast preference
 * @property {'bubble' | 'bar'} [messageStyle] User message style preference
 * @property {boolean} [motion] Reads only the declared transition and animation, without the freeze styles
 */

/**
 * Generates the capture matrix combinations.
 *
 * Full matrix (44 combinations):
 * - 5 themes x 6 accents at 1440px (glass=standard, ambient=on) => 30
 * - system preference with prefers-color-scheme dark & light (violet, 1440px) => 2
 * - glass subtle & vivid in dark & light (violet, 1440px; standard covered above) => 4
 * - ambient off in dark & light (violet, 1440px) => 2
 * - viewport width 900px in dark & light (violet) => 2
 * - interactive states hover & focus-visible in dark & light (violet, 1440px) => 4
 *
 * The `extra` set (16 combinations, dark & light, violet, 1440px) covers what the default one does not see: desktop
 * window rules, enhanced chat contrast, bar messages, declared motion, and hover/active/focus-within read on the
 * forced element and its descendants. It is separate so an existing default capture stays valid.
 *
 * @param {{ quick?: boolean; set?: 'default' | 'extra' }} [options]
 * @returns {MatrixCombination[]}
 */
export function getMatrixCombinations(options = {}) {
  const quick = Boolean(options.quick)

  if (options.set === 'extra') {
    /** @type {Array<[string, Partial<MatrixCombination>]>} */
    const variations = [
      ['desktop', { desktop: true }],
      ['contrast-enhanced', { contrast: 'enhanced' }],
      ['message-bar', { messageStyle: 'bar' }],
      ['contrast-enhanced__message-bar', { contrast: 'enhanced', messageStyle: 'bar' }],
      ['motion', { motion: true }],
      ['state-hover-tree', { interactiveState: 'hover-tree' }],
      ['state-active-tree', { interactiveState: 'active-tree' }],
      ['state-focus-within-tree', { interactiveState: 'focus-within-tree' }],
    ]
    return /** @type {const} */ (['dark', 'light']).flatMap((theme) =>
      variations.map(([name, overrides]) => ({
        id: `${theme}__violet__${name}__w1440`,
        themePreference: theme,
        resolvedTheme: theme,
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: null,
        ...overrides,
      })),
    )
  }

  if (quick) {
    return [
      {
        id: 'dark__violet__glass-standard__ambient-on__w1440',
        themePreference: 'dark',
        resolvedTheme: 'dark',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: null,
      },
      {
        id: 'light__violet__glass-standard__ambient-on__w1440',
        themePreference: 'light',
        resolvedTheme: 'light',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: null,
      },
      {
        id: 'dark__violet__state-hover__w1440',
        themePreference: 'dark',
        resolvedTheme: 'dark',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: 'hover',
      },
      {
        id: 'light__violet__state-hover__w1440',
        themePreference: 'light',
        resolvedTheme: 'light',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: 'hover',
      },
      {
        id: 'dark__violet__state-focus-visible__w1440',
        themePreference: 'dark',
        resolvedTheme: 'dark',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: 'focus-visible',
      },
      {
        id: 'light__violet__state-focus-visible__w1440',
        themePreference: 'light',
        resolvedTheme: 'light',
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: 'focus-visible',
      },
    ]
  }

  /** @type {MatrixCombination[]} */
  const combos = []

  // 1. 5 themes x 6 accents at 1440px (glass=standard, ambient=on)
  for (const theme of BUILTIN_THEMES) {
    for (const accent of BUILTIN_ACCENTS) {
      combos.push({
        id: `${theme}__${accent}__glass-standard__ambient-on__w1440`,
        themePreference: theme,
        resolvedTheme: theme,
        accent,
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: null,
      })
    }
  }

  // 2. system preference with prefers-color-scheme dark & light
  for (const scheme of /** @type {const} */ (['dark', 'light'])) {
    combos.push({
      id: `system-${scheme}__violet__glass-standard__ambient-on__w1440`,
      themePreference: 'system',
      resolvedTheme: scheme,
      accent: 'violet',
      glass: 'standard',
      ambient: 'on',
      width: 1440,
      height: 900,
      colorScheme: scheme,
      interactiveState: null,
    })
  }

  // 3. glass subtle & vivid (standard already covered above)
  for (const theme of /** @type {const} */ (['dark', 'light'])) {
    for (const glass of /** @type {const} */ (['subtle', 'vivid'])) {
      combos.push({
        id: `${theme}__violet__glass-${glass}__ambient-on__w1440`,
        themePreference: theme,
        resolvedTheme: theme,
        accent: 'violet',
        glass,
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: null,
      })
    }
  }

  // 4. ambient off
  for (const theme of /** @type {const} */ (['dark', 'light'])) {
    combos.push({
      id: `${theme}__violet__glass-standard__ambient-off__w1440`,
      themePreference: theme,
      resolvedTheme: theme,
      accent: 'violet',
      glass: 'standard',
      ambient: 'off',
      width: 1440,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    })
  }

  // 5. interactive states hover & focus-visible in dark & light with violet accent (at 1440px before resizing to 900px)
  for (const theme of /** @type {const} */ (['dark', 'light'])) {
    for (const state of /** @type {const} */ (['hover', 'focus-visible'])) {
      combos.push({
        id: `${theme}__violet__state-${state}__w1440`,
        themePreference: theme,
        resolvedTheme: theme,
        accent: 'violet',
        glass: 'standard',
        ambient: 'on',
        width: 1440,
        height: 900,
        colorScheme: null,
        interactiveState: state,
      })
    }
  }

  // 6. viewport width 900px
  for (const theme of /** @type {const} */ (['dark', 'light'])) {
    combos.push({
      id: `${theme}__violet__glass-standard__ambient-on__w900`,
      themePreference: theme,
      resolvedTheme: theme,
      accent: 'violet',
      glass: 'standard',
      ambient: 'on',
      width: 900,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    })
  }

  return combos
}
