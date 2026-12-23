import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  closeThemeEditor,
  focusThemeEditor,
  openThemeEditor,
  themeEditorOpenStore,
} from '../../src/features/themes/editor/contract'

describe('theme editor open state', () => {
  afterEach(() => closeThemeEditor())

  it('opens on the colors tab, follows the selected target and closes', () => {
    const listener = vi.fn()
    const unsubscribe = themeEditorOpenStore.subscribe(listener)
    openThemeEditor('thm_a')
    expect(themeEditorOpenStore.getSnapshot()).toEqual({ themeId: 'thm_a', target: { tab: 'colors' } })
    focusThemeEditor({ tab: 'parts', part: 'button' })
    expect(themeEditorOpenStore.getSnapshot()?.target).toEqual({ tab: 'parts', part: 'button' })
    closeThemeEditor()
    expect(themeEditorOpenStore.getSnapshot()).toBeNull()
    expect(listener).toHaveBeenCalledTimes(3)
    unsubscribe()
  })

  it('ignores a selection while the editor is closed', () => {
    focusThemeEditor({ tab: 'parts', part: 'button' })
    expect(themeEditorOpenStore.getSnapshot()).toBeNull()
  })
})
