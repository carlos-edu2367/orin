import { describe, expect, it } from 'vitest'
import liquidGlassCss from '../../src/styles/liquidGlass.css?raw'
import {
  ORIN_EASE_SNAPPY,
  ORIN_FADE_BLUR,
  ORIN_SPRING_GENTLE,
  ORIN_SPRING_SHEET,
  ORIN_SPRING_SNAPPY,
  motionTransition,
} from '../../src/styles/motion'

const strippedCss = liquidGlassCss.replace(/\/\*[\s\S]*?\*\//g, '')

function extractRuleBlock(css: string, selectorSnippet: string): string {
  const escaped = selectorSnippet.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = css.match(new RegExp(`${escaped}[^{]*\\{([\\s\\S]*?)\\}`, 'm'))
  return match?.[1] ?? ''
}

describe('Orin Liquid Glass design system (liquidGlass.css + motion.ts)', () => {
  it('defines canonical --orin-glass-* tokens for all 5 themes (dark, carbon, midnight, forest, light)', () => {
    const darkBlock = extractRuleBlock(strippedCss, '[data-theme="dark"]')
    expect(darkBlock).toContain('--orin-glass-blur-sm: 14px')
    expect(darkBlock).toContain('--orin-glass-blur-md: 28px')
    expect(darkBlock).toContain('--orin-glass-blur-lg: 44px')
    expect(darkBlock).toContain('--orin-glass-saturate: 160%')
    expect(darkBlock).toContain('--orin-radius-pill: 9999px')
    expect(darkBlock).toContain('--orin-radius-card: 24px')
    expect(darkBlock).toContain('--orin-radius-sheet: 32px')
    expect(darkBlock).toContain('--orin-spring-snappy: cubic-bezier(0.22, 1, 0.36, 1)')

    const requiredThemeTokens = [
      '--orin-glass-fill-subtle',
      '--orin-glass-fill-elevated',
      '--orin-glass-fill-pill',
      '--orin-glass-fill-top',
      '--orin-glass-fill-bottom',
      '--orin-glass-border',
      '--orin-glass-highlight',
      '--orin-glass-shadow',
      '--orin-glass-shadow-sm',
    ] as const

    for (const theme of ['dark', 'carbon', 'midnight', 'forest', 'light'] as const) {
      const block = extractRuleBlock(strippedCss, `[data-theme="${theme}"]`)
      expect(block, `Missing [data-theme="${theme}"] block`).not.toBe('')
      for (const token of requiredThemeTokens) {
        expect(block, `Theme ${theme} missing ${token}`).toContain(token)
      }
    }
  })

  it('defines data-glass intensity modifiers for subtle, standard, and vivid', () => {
    const subtleBlock = extractRuleBlock(strippedCss, 'html[data-glass="subtle"]')
    expect(subtleBlock).toContain('--orin-glass-blur-sm: 8px')
    expect(subtleBlock).toContain('--orin-glass-blur-md: 16px')
    expect(subtleBlock).toContain('--orin-glass-blur-lg: 24px')
    expect(subtleBlock).toContain('--orin-glass-saturate: 130%')

    const standardBlock = extractRuleBlock(strippedCss, 'html[data-glass="standard"]')
    expect(standardBlock).toContain('--orin-glass-blur-sm: 14px')
    expect(standardBlock).toContain('--orin-glass-blur-md: 28px')
    expect(standardBlock).toContain('--orin-glass-blur-lg: 44px')
    expect(standardBlock).toContain('--orin-glass-saturate: 160%')

    const vividBlock = extractRuleBlock(strippedCss, 'html[data-glass="vivid"]')
    expect(vividBlock).toContain('--orin-glass-blur-sm: 18px')
    expect(vividBlock).toContain('--orin-glass-blur-md: 36px')
    expect(vividBlock).toContain('--orin-glass-blur-lg: 54px')
    expect(vividBlock).toContain('--orin-glass-saturate: 185%')
  })

  it('provides all semantic utility classes and pairs every backdrop-filter with -webkit-backdrop-filter', () => {
    const utilityClasses = [
      '.orin-glass-pill',
      '.orin-glass-card',
      '.orin-glass-sheet',
      '.orin-glass-popover',
      '.orin-glass-composer',
      '.orin-ambient-halo',
      '.orin-glass-divider',
      '.orin-glass-button',
      '.orin-glass-button--primary',
    ] as const

    for (const cls of utilityClasses) {
      expect(strippedCss).toContain(cls)
    }

    const blurClasses = [
      '.orin-glass-pill',
      '.orin-glass-card',
      '.orin-glass-sheet',
      '.orin-glass-popover',
      '.orin-glass-composer',
      '.orin-glass-button',
    ] as const

    for (const cls of blurClasses) {
      const block = extractRuleBlock(strippedCss, cls)
      expect(block, `${cls} must define backdrop-filter`).toMatch(/(?:^|[\s;])backdrop-filter\s*:/)
      expect(block, `${cls} must define -webkit-backdrop-filter`).toMatch(/-webkit-backdrop-filter\s*:/)
    }

    const backdropCount = (strippedCss.match(/(?:^|[\s;{])backdrop-filter\s*:/gm) ?? []).length
    const webkitBackdropCount = (strippedCss.match(/-webkit-backdrop-filter\s*:/g) ?? []).length
    expect(backdropCount).toBeGreaterThan(0)
    expect(webkitBackdropCount).toBe(backdropCount)
  })

  it('includes @supports not (backdrop-filter: blur(1px)) WCAG AA fallback including light theme', () => {
    expect(strippedCss).toContain('@supports not (backdrop-filter: blur(1px))')
    const supportsIdx = strippedCss.indexOf('@supports not (backdrop-filter: blur(1px))')
    const fallbackSection = strippedCss.slice(supportsIdx)
    expect(fallbackSection).toContain('.orin-glass-pill')
    expect(fallbackSection).toContain('.orin-glass-card')
    expect(fallbackSection).toContain('.orin-glass-sheet')
    expect(fallbackSection).toContain('.orin-glass-popover')
    expect(fallbackSection).toContain('.orin-glass-composer')
    expect(fallbackSection).toContain('[data-theme="light"]')
  })

  it('pauses continuous decorative animations in data-window-active="false" without setting transition-duration: 0.01ms', () => {
    const reduceMotionBlock = extractRuleBlock(strippedCss, 'html[data-reduce-motion="true"]')
    expect(reduceMotionBlock).toContain('animation-duration: 0.01ms !important')
    expect(reduceMotionBlock).toContain('animation-iteration-count: 1 !important')
    expect(reduceMotionBlock).toContain('transition-duration: 0.01ms !important')
    expect(strippedCss).toContain('body.reduce-motion')

    const windowInactiveMatches = [
      ...strippedCss.matchAll(/([^{}]*data-window-active="false"[^{}]*)\{([^}]*)\}/g),
    ]
    expect(windowInactiveMatches.length).toBeGreaterThan(0)

    const combinedSelectors = windowInactiveMatches.map((m) => m[1]).join('\n')
    const combinedDeclarations = windowInactiveMatches.map((m) => m[2]).join('\n')

    expect(combinedSelectors).toContain('.orin-ambient-halo')
    expect(combinedSelectors).toContain('.pulse-avatar--animated')
    expect(combinedSelectors).toContain('.pulse-avatar__ring')
    expect(combinedSelectors).toContain('.pulse-avatar__orbit')
    expect(combinedDeclarations).toContain('animation-play-state: paused !important')
    expect(combinedDeclarations).not.toMatch(/transition-duration\s*:\s*0\.01ms/i)
  })

  it('never uses @media (prefers-color-scheme) and keeps balanced CSS braces', () => {
    expect(liquidGlassCss).not.toMatch(/@media\s*\([^)]*prefers-color-scheme/i)
    const openBraces = (strippedCss.match(/\{/g) ?? []).length
    const closeBraces = (strippedCss.match(/\}/g) ?? []).length
    expect(openBraces).toBe(closeBraces)
  })

  it('exports Liquid Glass motion presets and honors reduceMotion in motionTransition()', () => {
    expect(ORIN_EASE_SNAPPY).toEqual([0.22, 1, 0.36, 1])
    expect(ORIN_SPRING_SNAPPY).toMatchObject({ type: 'spring' })
    expect(ORIN_SPRING_GENTLE).toMatchObject({ type: 'spring' })
    expect(ORIN_SPRING_SHEET).toMatchObject({ type: 'spring' })
    expect(ORIN_FADE_BLUR).toMatchObject({ ease: ORIN_EASE_SNAPPY })

    expect(motionTransition(ORIN_SPRING_SNAPPY, false)).toBe(ORIN_SPRING_SNAPPY)
    expect(motionTransition(ORIN_SPRING_SNAPPY, true)).toEqual({ duration: 0 })
    expect(motionTransition(ORIN_FADE_BLUR, true)).toEqual({ duration: 0 })
  })
})
