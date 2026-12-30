import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type FormEvent, type KeyboardEvent, type ReactNode } from 'react'
import type { ApiClient } from '../../api/client'
import type { CodePermissionMode } from '../../api/codeMode'
import type { PluginCommand } from '../../api/plugins'
import type { CatalogCommand } from '../../api/sessionTools'
import type { BuiltinCommand } from '../commands/builtins'
import { PENDING, useKeybindingHandlers, useKeybindings } from '../keybindings/engine'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import type { SkillSummary } from '../../api/skills'
import type { CodeModeChoice, ConversationMode, SubagentDisplayMode } from '../../api/conversations'
import type { TodoItem } from './activityTypes'
import { useTheme } from '../../app/ThemeContext'
import { EffortPicker, type EffortPickerProps } from '../../components/EffortPicker'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { AgentMapPopover, type AgentMapControlProps } from './AgentMapPopover'
import { CliAccountSwitcher, type CliAccountSwitcherProps } from './CliAccountSwitcher'
import { AttachmentChips, type ComposerAttachment } from './AttachmentChips'
import { CommandPicker, slashItems } from './CommandPicker'
import { DictationQuickPopover } from './DictationQuickPopover'
import { applyFileMention, detectFileMention, FileMentionPicker, matchingAgents, type MentionAgent } from './FileMentionPicker'
import { LevelMeter } from './live/LevelMeter'
import { useVoiceDictation, type DictationCommitMeta } from './live/useVoiceDictation'
import { QuotaPopover, type QuotaPopoverProps } from './QuotaPopover'
import { mergeSubscriptionsWithCliAccount } from './activeCliAccountQuota'
import { SteeringQueueBanner } from './SteeringQueueBanner'
import { TodoBar } from './TodoBar'
import {
  GitBranchIcon,
  PermissionModeIcon,
  SAFE_PERMISSION_CYCLE,
  SessionContextPopover,
  formatPermissionModePill,
  formatPermissionModeTitle,
  type SessionContextPopoverProps,
} from './SessionContextPopover'

export { formatPermissionModePill, formatPermissionModeTitle }

export type ComposerSubagentModeControlProps = {
  mode: SubagentDisplayMode
  loading?: boolean
  runningSubagents?: number
  stalledSubagents?: number
  onToggle: () => void
}

export type ComposerProps = {
  value?: string
  onSend?: (value?: string) => void
  mode?: ConversationMode
  onModeChange?: (mode: ConversationMode) => void
  isLiveVoiceActive?: boolean
  onToggleLiveVoice?: () => void
  onChange?: (value: string) => void
  onSubmit?: () => void
  onStop?: () => void
  running?: boolean
  disabled?: boolean
  placeholder?: string
  /** Rendered inside the composer, under the input: provider/model pickers. */
  settings?: ReactNode
  hint?: string
  error?: string | null
  autoFocus?: boolean
  /** Shown under the composer as a persistent explanation, not an error. */
  notice?: string | null
  /** Bumped by the owner to pull focus back after a failed submit. */
  focusSignal?: number
  /**
   * Blocks sending while leaving the text editable. A person whose session
   * needs refreshing should still be able to write and keep their draft.
   */
  canSend?: boolean
  /** Files chosen, dropped, or pasted, waiting to be sent alongside the text. */
  attachments?: ComposerAttachment[]
  onAttach?: (files: File[]) => void
  onRemoveAttachment?: (id: string) => void
  /** Active plugin commands offered by the `/` picker. */
  commands?: PluginCommand[]
  /** Available skills offered alongside plugin commands by the `/` picker. */
  skills?: SkillSummary[]
  /** W7: Orin's built-in commands the chat implements, and the folder's own skills and commands. */
  builtinCommands?: readonly BuiltinCommand[]
  catalogCommands?: readonly CatalogCommand[]
  /** W7 chat:sendNow — interrupt the running turn and send this text. */
  onSendNow?: () => void
  /** W7 chat:modelPicker. */
  onOpenModelPicker?: () => void
  /** W7: picking a built-in that takes no arguments runs it at once (as Claude Code does). */
  onRunCommand?: (text: string) => void
  /** W7: Enter while a turn runs puts the text in the queue (the turn reads it between steps). */
  onQueue?: () => void
  /** W7: Escape twice on an empty composer opens the rewind picker. */
  onOpenRewind?: () => void
  /** W7: the person's earlier messages in this conversation, oldest first (up/down and ctrl+r). */
  history?: readonly string[]
  codeMode?: CodeModeChoice
  onCodeModeChange?: (value: CodeModeChoice) => void
  /** Compact segmented mode switch (`[Chat | >_ Code]`) rendered in the composer bar on Home. */
  modeSwitch?: { mode: 'chat' | 'code'; onModeChange: (mode: 'chat' | 'code') => void }
  /** Unified progressive-disclosure popover for workspace, permission, worktree, and project. */
  sessionContext?: SessionContextPopoverProps
  /** When true, hides the Chat/Code mode toggle button (e.g. inside an active conversation). */
  hideCodeModeToggle?: boolean
  /** Immutable mode of an existing conversation ('chat' | 'code'). */
  conversationMode?: ConversationMode
  codePermissionMode?: CodePermissionMode
  onCodePermissionModeChange?: (value: CodePermissionMode) => void
  /** Live TodoWrite / Task checklist pinned directly above the composer input. */
  todos?: TodoItem[]
  /** Workspace file paths offered by the `@` mention picker. */
  workspaceFiles?: string[]
  /** Optional async lookup for workspace files matching the typed `@query`. */
  onSearchWorkspaceFiles?: (query: string) => Promise<string[]>
  /** The person's agents, offered by the `@` picker before the files (`@name` asks for that agent). */
  mentionAgents?: MentionAgent[]
  /** Whether Git Worktree isolation is active for this Code session. */
  worktreeIsolated?: boolean
  onWorktreeIsolatedChange?: (isolated: boolean) => void
  worktreeBranch?: string | null
  /** 0.13 WS-E4: Effort selector and single-turn "Pensar mais" boost button. */
  effortControl?: EffortPickerProps
  /** Tree-style Agent Map + Session Tasks popover placed next to effort controls. */
  agentMapControl?: AgentMapControlProps
  /** One-click toggle between 'background' (clean chat) and 'inline' subagent activity. */
  subagentModeControl?: ComposerSubagentModeControlProps
  /** Multi-account CLI switcher (only rendered when 2+ enabled accounts are configured). */
  cliAccountControl?: CliAccountSwitcherProps
  /** 0.13 WS-E6: Subscription quota ring and popover next to the model/effort controls. */
  quotaControl?: QuotaPopoverProps
  /** `/btw`: true while the ephemeral card is open above the composer (first Escape closes it without stopping the turn). */
  btwOpen?: boolean
  onDismissBtw?: () => void
  /** R-73: explicit queue visibility and one-click interrupt + resend while a turn is running. */
  queuedCount?: number
  queuedPreview?: string
  onInterruptAndResend?: () => void
  onTriggerBtw?: () => void
  /** Applies the serene, pill-capsule messaging styling used in Pulse chats. */
  pulseFriendly?: boolean
  /** Optional API client for inline voice dictation (falls back to createBrowserApiClient). */
  client?: ApiClient
  /** Preferred language hint for dictation STT (e.g. 'pt-BR' or 'auto'). */
  voiceLanguage?: string
  /** Opens voice settings (drawer or Settings -> Voice). */
  onOpenVoiceSettings?: () => void
}

const MAX_ROWS_HEIGHT = 260

function formatDictationDuration(elapsedMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(elapsedMs / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
}

function isOtherEditableElement(
  node: EventTarget | Element | null,
  composerTextarea: HTMLTextAreaElement | null,
): boolean {
  if (!(node instanceof HTMLElement)) return false
  if (node === composerTextarea) return false
  const tag = node.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA') return true
  if (node.isContentEditable) return true
  const editableAttr = node.getAttribute('contenteditable')
  if (editableAttr === '' || editableAttr === 'true') return true
  return Boolean(node.closest('[contenteditable=""], [contenteditable="true"]'))
}

function isBlockedForDictationShortcut(
  target: EventTarget | null,
  composerTextarea: HTMLTextAreaElement | null,
): boolean {
  if (typeof document !== 'undefined') {
    if (document.querySelector('[aria-modal="true"]')) return true
    if (isOtherEditableElement(document.activeElement, composerTextarea)) return true
  }
  return isOtherEditableElement(target, composerTextarea)
}

function isDangerousAutoSendText(text: string): boolean {
  const trimmed = text.trim()
  return trimmed.startsWith('/') || trimmed.startsWith('!')
}

/**
 * Pure helper that inserts dictated text at the captured caret / selection range,
 * adding spacing before or after only when needed so double spaces never occur.
 */
export function insertDictatedText(
  currentValue: string,
  dictatedText: string,
  selectionStart?: number | null,
  selectionEnd?: number | null,
): { nextValue: string; nextCaret: number } {
  const clean = dictatedText.trim()
  const rawStart =
    typeof selectionStart === 'number' && Number.isFinite(selectionStart)
      ? Math.max(0, Math.min(currentValue.length, selectionStart))
      : currentValue.length
  const rawEnd =
    typeof selectionEnd === 'number' && Number.isFinite(selectionEnd)
      ? Math.max(rawStart, Math.min(currentValue.length, selectionEnd))
      : rawStart
  if (!clean) {
    return { nextValue: currentValue, nextCaret: rawEnd }
  }
  const before = currentValue.slice(0, rawStart)
  const after = currentValue.slice(rawEnd)
  const needsLeadingSpace =
    before.length > 0 &&
    !/[\s([{«“"']$/.test(before) &&
    !/^[,.;:!?)\]}»”"']/.test(clean)
  const needsTrailingSpace =
    after.length > 0 &&
    !/^[\s,.;:!?)\]}»”"']/.test(after)
  const prefix = needsLeadingSpace ? ' ' : ''
  const suffix = needsTrailingSpace ? ' ' : ''
  const nextValue = `${before}${prefix}${clean}${suffix}${after}`
  const nextCaret = before.length + prefix.length + clean.length
  return { nextValue, nextCaret }
}

/**
 * The single place a person types.
 *
 * Provider and model live inside it as small, quiet controls rather than as
 * separate form fields, because the message is the action and the configuration
 * is not. Send becomes Stop while a turn runs, in place, so the control the user
 * is already looking at is the one that ends the run.
 */
/** The `skip`-th most recent message containing `query` (case-insensitive), or null. */
export function findInHistory(history: readonly string[], query: string, skip: number): string | null {
  const needle = query.trim().toLowerCase()
  if (!needle) return null
  const matches = [...history].reverse().filter((item) => item.toLowerCase().includes(needle))
  return matches.length > 0 ? matches[Math.min(skip, matches.length - 1)] : null
}

export function Composer({
  value = '', onSend, onChange = () => {}, onSubmit = () => {}, onStop, running = false, disabled = false,
  placeholder = 'Descreva o que você precisa…', settings, hint, error, autoFocus, notice, focusSignal = 0, canSend = true,
  attachments = [], onAttach = () => {}, onRemoveAttachment = () => {}, commands = [], skills = [],
  builtinCommands = [], catalogCommands = [], onSendNow, onOpenModelPicker, onRunCommand, onQueue, onOpenRewind, history = [],
  mode,
  codeMode = 'auto', onCodeModeChange, modeSwitch, sessionContext, hideCodeModeToggle = false, conversationMode,
  codePermissionMode, onCodePermissionModeChange, todos,
  workspaceFiles = [], onSearchWorkspaceFiles, mentionAgents = [],
  worktreeIsolated, onWorktreeIsolatedChange, worktreeBranch = null,
  effortControl,
  agentMapControl,
  subagentModeControl,
  cliAccountControl,
  quotaControl,
  btwOpen = false,
  onDismissBtw,
  queuedCount = 0,
  queuedPreview,
  onInterruptAndResend,
  onTriggerBtw,
  pulseFriendly = false,
  isLiveVoiceActive = false, onToggleLiveVoice,
  client,
  voiceLanguage,
  onOpenVoiceSettings,
}: ComposerProps) {
  const externalMode: 'chat' | 'code' =
    modeSwitch?.mode === 'code' || mode === 'code' || conversationMode === 'code' || codeMode === 'code'
      ? 'code'
      : 'chat'
  const [internalAutoMode, setInternalAutoMode] = useState<'chat' | 'code'>(externalMode)
  const [prevExternalMode, setPrevExternalMode] = useState<'chat' | 'code'>(externalMode)
  if (externalMode !== prevExternalMode) {
    setPrevExternalMode(externalMode)
    setInternalAutoMode(externalMode)
  }
  const effectiveCodeMode: CodeModeChoice =
    modeSwitch?.mode ?? conversationMode ?? (internalAutoMode === 'code' ? 'code' : codeMode)
  const showCodeModeToggle = Boolean(!modeSwitch && onCodeModeChange && !hideCodeModeToggle && conversationMode === undefined)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const micButtonRef = useRef<HTMLButtonElement>(null)
  const pttActiveRef = useRef(false)
  const [dictationPopoverOpen, setDictationPopoverOpen] = useState(false)
  const [focused, setFocused] = useState(false)
  const [caretPosition, setCaretPosition] = useState<number | undefined>(undefined)
  const [internalPermissionMode, setInternalPermissionMode] = useState<CodePermissionMode>(
    sessionContext?.permissionMode ?? codePermissionMode ?? (conversationMode === 'code' ? 'accept_edits' : 'ask_permissions'),
  )
  const [internalWorktreeIsolated, setInternalWorktreeIsolated] = useState(false)
  const activePermissionMode = sessionContext?.permissionMode ?? codePermissionMode ?? internalPermissionMode
  const activeWorktreeIsolated = sessionContext?.worktreeIsolated ?? worktreeIsolated ?? internalWorktreeIsolated
  const reduced = useReducedMotion()
  const { todoBarPlacement } = useTheme()
  const protectedPermissionPill = useProtectedSurface()
  const showFloatingTodoBar = Boolean(
    todos && todos.length > 0 && (!agentMapControl || todoBarPlacement === 'composer'),
  )

  const valueRef = useRef(value)
  const canSendRef = useRef(canSend)
  const disabledRef = useRef(disabled)
  const runningRef = useRef(running)
  const onChangeRef = useRef(onChange)
  const onSendRef = useRef(onSend)
  // W7-R12 & dictation auto-send: a recalled or dictated draft is sent once the composer reflects it.
  const sendAfterEdit = useRef<string | null>(null)

  const handleDictationCommit = useCallback((dictatedText: string, meta: DictationCommitMeta) => {
    const currentValue = valueRef.current
    const editedDuringRecording =
      meta.valueAtStart !== null && currentValue !== meta.valueAtStart
    let insertStart = meta.selectionStart
    let insertEnd = meta.selectionEnd
    if (editedDuringRecording) {
      const el = textareaRef.current
      if (el && document.activeElement === el) {
        insertStart = el.selectionStart ?? currentValue.length
        insertEnd = el.selectionEnd ?? currentValue.length
      } else {
        insertStart = currentValue.length
        insertEnd = currentValue.length
      }
    }
    const { nextValue, nextCaret } = insertDictatedText(
      currentValue,
      dictatedText,
      insertStart,
      insertEnd,
    )
    const blockedByCommandPrefix =
      isDangerousAutoSendText(dictatedText) || isDangerousAutoSendText(nextValue)
    const shouldAutoSend = Boolean(
      meta.autoSend &&
      !blockedByCommandPrefix &&
      canSendRef.current &&
      !disabledRef.current &&
      !runningRef.current &&
      nextValue.trim(),
    )
    if (shouldAutoSend && onSendRef.current) {
      onChangeRef.current(nextValue)
      onSendRef.current(nextValue)
      return
    }
    if (shouldAutoSend) {
      sendAfterEdit.current = nextValue
    }
    onChangeRef.current(nextValue)
    requestAnimationFrame(() => {
      const el = textareaRef.current
      if (!el) return
      const active = document.activeElement
      const canRestoreFocus = !active || active === document.body || active === el
      if (!canRestoreFocus) return
      el.focus()
      try {
        el.setSelectionRange(nextCaret, nextCaret)
      } catch {
        // Ignore selection errors on unfocused or hidden inputs
      }
      setCaretPosition(nextCaret)
    })
  }, [])

  const dictation = useVoiceDictation({
    client: client ?? sessionContext?.client,
    language: voiceLanguage,
    disabled,
    onCommit: handleDictationCommit,
  })
  const dictationRef = useRef(dictation)

  useEffect(() => {
    valueRef.current = value
    canSendRef.current = canSend
    disabledRef.current = disabled
    runningRef.current = running
    onChangeRef.current = onChange
    onSendRef.current = onSend
    dictationRef.current = dictation
  }, [value, canSend, disabled, running, onChange, onSend, dictation])

  const captureCaretAnchor = useCallback(() => {
    const el = textareaRef.current
    const currentValue = valueRef.current
    if (!el) {
      return {
        selectionStart: currentValue.length,
        selectionEnd: currentValue.length,
        valueAtStart: currentValue,
      }
    }
    return {
      selectionStart: el.selectionStart ?? currentValue.length,
      selectionEnd: el.selectionEnd ?? currentValue.length,
      valueAtStart: currentValue,
    }
  }, [])

  useEffect(() => {
    if (!onToggleLiveVoice) return
    function handleGlobalAltL(event: globalThis.KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'l') {
        event.preventDefault()
        onToggleLiveVoice?.()
      }
    }
    window.addEventListener('keydown', handleGlobalAltL)
    return () => window.removeEventListener('keydown', handleGlobalAltL)
  }, [onToggleLiveVoice])

  // Push-to-talk Alt+D: hold to record, release D or Alt (or lose window focus) to stop & transcribe.
  useEffect(() => {
    function handlePttKeyDown(event: globalThis.KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape' && dictationRef.current.isActive) {
        event.preventDefault()
        event.stopPropagation()
        pttActiveRef.current = false
        dictationRef.current.cancel()
        return
      }
      if (pttActiveRef.current && !event.altKey) {
        pttActiveRef.current = false
        void dictationRef.current.stop()
      }
      const isKeyD = event.code === 'KeyD' || (!event.code && event.key.toLowerCase() === 'd')
      if (
        event.altKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        isKeyD &&
        !disabledRef.current
      ) {
        if (isBlockedForDictationShortcut(event.target, textareaRef.current)) return
        event.preventDefault()
        if (event.repeat) return
        const currentStatus = dictationRef.current.status
        if (currentStatus !== 'idle' && currentStatus !== 'error') return
        setDictationPopoverOpen(false)
        pttActiveRef.current = true
        void dictationRef.current.start(captureCaretAnchor())
      }
    }
    function handlePttKeyUp(event: globalThis.KeyboardEvent) {
      if (!pttActiveRef.current) return
      const key = event.key.toLowerCase()
      if (
        event.code === 'KeyD' ||
        event.code === 'AltLeft' ||
        event.code === 'AltRight' ||
        event.key === 'Alt' ||
        key === 'd'
      ) {
        pttActiveRef.current = false
        void dictationRef.current.stop()
      }
    }
    function handlePointerMove(event: PointerEvent) {
      if (!pttActiveRef.current || event.altKey) return
      pttActiveRef.current = false
      void dictationRef.current.stop()
    }
    function handleWindowBlur() {
      if (!pttActiveRef.current) return
      pttActiveRef.current = false
      void dictationRef.current.stop()
    }
    window.addEventListener('keydown', handlePttKeyDown)
    window.addEventListener('keyup', handlePttKeyUp)
    window.addEventListener('pointermove', handlePointerMove)
    window.addEventListener('blur', handleWindowBlur)
    return () => {
      window.removeEventListener('keydown', handlePttKeyDown)
      window.removeEventListener('keyup', handlePttKeyUp)
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('blur', handleWindowBlur)
    }
  }, [captureCaretAnchor])

  function changePermissionMode(next: CodePermissionMode) {
    setInternalPermissionMode(next)
    onCodePermissionModeChange?.(next)
    sessionContext?.onPermissionModeChange?.(next)
  }

  function stepPermissionMode() {
    if (activePermissionMode === 'auto' || activePermissionMode === 'dont_ask') {
      changePermissionMode('ask_permissions')
      return
    }
    const idx = SAFE_PERMISSION_CYCLE.indexOf(activePermissionMode)
    const next = SAFE_PERMISSION_CYCLE[(idx === -1 ? 0 : idx + 1) % SAFE_PERMISSION_CYCLE.length]
    changePermissionMode(next)
  }

  function changeWorktreeIsolated(next: boolean) {
    setInternalWorktreeIsolated(next)
    onWorktreeIsolatedChange?.(next)
    sessionContext?.onWorktreeIsolatedChange?.(next)
  }

  // The picker only claims the keyboard while the message is exactly a
  // command being typed from the very start. Anything else — a path, a
  // regex, a second word — leaves Enter-to-send alone.
  const commandQuery = /^\/[^\s/]*$/.test(value) ? value.slice(1) : null
  const [dismissed, setDismissed] = useState(false)
  // A dismissal (Escape, or picking a command) only applies to the command
  // being typed at that moment; once the person leaves and re-enters command
  // shape, the picker is available again. Adjusted during render, React's
  // documented pattern for this, rather than in an effect.
  const [previousCommandQuery, setPreviousCommandQuery] = useState(commandQuery)
  if (commandQuery !== previousCommandQuery) {
    setPreviousCommandQuery(commandQuery)
    if (commandQuery === null) setDismissed(false)
  }
  const pickerHasMatches = commandQuery !== null && slashItems(commandQuery, commands, skills, builtinCommands, catalogCommands).length > 0
  const pickerOpen = commandQuery !== null && !dismissed && pickerHasMatches

  // `@file` mention autocomplete anywhere in the composer text.
  const activeMention = detectFileMention(value, caretPosition)
  const mentionQuery = activeMention?.query ?? null
  const [mentionDismissed, setMentionDismissed] = useState(false)
  const [previousMentionKey, setPreviousMentionKey] = useState<string | null>(null)
  const currentMentionKey = activeMention ? `${activeMention.startIndex}:${activeMention.query}` : null
  if (currentMentionKey !== previousMentionKey) {
    setPreviousMentionKey(currentMentionKey)
    if (currentMentionKey === null || !previousMentionKey || !currentMentionKey.startsWith(`${activeMention?.startIndex}:`)) {
      setMentionDismissed(false)
    } else {
      setMentionDismissed(false)
    }
  }

  const [fetchedMentionResult, setFetchedMentionResult] = useState<{ query: string; items: string[] } | null>(null)

  useEffect(() => {
    if (mentionQuery === null || mentionDismissed || !onSearchWorkspaceFiles) return
    let cancelled = false
    onSearchWorkspaceFiles(mentionQuery)
      .then((items) => {
        if (!cancelled) setFetchedMentionResult({ query: mentionQuery, items })
      })
      .catch(() => {
        if (!cancelled) setFetchedMentionResult({ query: mentionQuery, items: [] })
      })
    return () => {
      cancelled = true
    }
  }, [mentionQuery, mentionDismissed, onSearchWorkspaceFiles])

  const mentionLoading = Boolean(
    onSearchWorkspaceFiles &&
    mentionQuery !== null &&
    !mentionDismissed &&
    fetchedMentionResult?.query !== mentionQuery,
  )
  const fetchedFiles = fetchedMentionResult?.query === mentionQuery ? fetchedMentionResult.items : []
  const availableMentionFiles = onSearchWorkspaceFiles && fetchedFiles.length > 0 ? fetchedFiles : workspaceFiles
  const mentionHasMatches = mentionQuery !== null && (
    mentionLoading || matchingAgents(mentionAgents, mentionQuery).length > 0 || availableMentionFiles.some((file) => {
      const needle = mentionQuery.trim().toLowerCase()
      return !needle || file.toLowerCase().includes(needle)
    })
  )
  const mentionPickerOpen = activeMention !== null && !pickerOpen && !mentionDismissed && mentionHasMatches

  useEffect(() => {
    const element = textareaRef.current
    if (!element) return
    element.style.height = 'auto'
    element.style.height = `${Math.min(element.scrollHeight, MAX_ROWS_HEIGHT)}px`
  }, [value])

  useEffect(() => {
    if (autoFocus) textareaRef.current?.focus()
  }, [autoFocus])

  // A failed submit must not leave the keyboard stranded on a disabled button:
  // focus returns to the text the person still needs to edit or resend.
  useEffect(() => {
    if (focusSignal > 0) textareaRef.current?.focus()
  }, [focusSignal])

  // W7: `!command` in a Code conversation runs the command in the session's folder (the `!` shell mode).
  const shellMode = effectiveCodeMode === 'code' && value.startsWith('!')
  const slashText = value.trim().startsWith('/')
  const btwMode = /^\/btw(?:\s|$)/i.test(value.trim())

  function submit(event: FormEvent) {
    event.preventDefault()
    if (disabled || !canSend || (!value.trim() && attachments.length === 0)) return
    if (dictationRef.current.isActive) {
      pttActiveRef.current = false
      dictationRef.current.cancel()
    }
    if (running) {
      if (shellMode || slashText) {
        onSubmit()
      } else if (onQueue) {
        onQueue()
      }
      return
    }
    onSubmit()
  }

  /** The Enter path: while a turn runs a `!command` or `/command` routes to submit and other text/attachments are queued; otherwise it is sent. */
  function sendTyped() {
    if (dictationRef.current.isActive) {
      pttActiveRef.current = false
      dictationRef.current.cancel()
    }
    if (running) {
      // W7: `!command` and `/command` (including `/btw <question>`) route to onSubmit instead of being dropped by the queue.
      if (shellMode || slashText) onSubmit()
      else if (onQueue && canSend && (value.trim() || attachments.length > 0)) onQueue()
      return
    }
    if (!canSend) return
    if (value.trim() || attachments.length > 0) onSubmit()
  }

  useEffect(() => {
    const pending = sendAfterEdit.current
    if (pending === null) return
    sendAfterEdit.current = null
    if (value === pending) sendTyped()
  })

  const { match } = useKeybindings()
  const lastEscapeAt = useRef(0)
  // W7 history: where up/down is in `history`, and what was being typed before the first up.
  const historyAt = useRef<{ index: number; draft: string } | null>(null)
  const [historySearch, setHistorySearch] = useState<{ query: string; skip: number } | null>(null)
  const historyMatch = historySearch ? findInHistory(history, historySearch.query, historySearch.skip) : null

  function recall(direction: -1 | 1): boolean {
    const element = textareaRef.current
    const caret = element?.selectionStart ?? 0
    if (direction === -1 && value.slice(0, caret).includes('\n')) return false // not on the first line: the caret moves
    if (direction === 1 && value.slice(element?.selectionEnd ?? value.length).includes('\n')) return false
    let at = historyAt.current
    if (at && history[at.index] !== value) at = null // the person edited a recalled message: start over from here
    if (direction === -1) {
      if (history.length === 0) return false
      const index = at ? Math.max(0, at.index - 1) : history.length - 1
      historyAt.current = { index, draft: at ? at.draft : value }
      onChange(history[index])
      return true
    }
    if (!at) return false
    if (at.index + 1 >= history.length) {
      historyAt.current = null
      onChange(at.draft)
    } else {
      historyAt.current = { index: at.index + 1, draft: at.draft }
      onChange(history[at.index + 1])
    }
    return true
  }

  useKeybindingHandlers('HistorySearch', {
    'historySearch:next': () => setHistorySearch((current) => (current ? { ...current, skip: current.skip + 1 } : current)),
    'historySearch:accept': () => { if (historyMatch) onChange(historyMatch); setHistorySearch(null) },
    'historySearch:execute': () => {
      const text = historyMatch
      setHistorySearch(null)
      if (!text) return
      // W7-R12: the recalled text is put in the composer and sent the way Enter sends it (a `!command`, a queue
      // while a turn runs, the attachments), once the composer shows it.
      sendAfterEdit.current = text
      onChange(text)
    },
    'historySearch:cancel': () => setHistorySearch(null),
  }, historySearch !== null)

  function insertAtCaret(text: string) {
    const element = textareaRef.current
    const start = element?.selectionStart ?? value.length
    const end = element?.selectionEnd ?? value.length
    onChange(`${value.slice(0, start)}${text}${value.slice(end)}`)
    requestAnimationFrame(() => element?.setSelectionRange(start + text.length, start + text.length))
  }

  // W7: the Chat context of the keybinding engine (keybindings.json can rebind every one of these).
  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.nativeEvent.isComposing) return
    const pickerKeys = pickerOpen && ['Enter', 'Tab', 'ArrowUp', 'ArrowDown', 'Escape'].includes(event.key)
    if (pickerKeys) return
    if (mentionPickerOpen && ['Enter', 'Tab', 'ArrowUp', 'ArrowDown', 'Escape'].includes(event.key)) return
    const action = match(event.nativeEvent, ['Chat'])
    if (action === PENDING) { event.preventDefault(); return }
    const handled = (() => {
      switch (action) {
        case 'chat:cycleMode':
          if (!(effectiveCodeMode === 'code' || Boolean(sessionContext) || Boolean(onCodePermissionModeChange))) return false
          stepPermissionMode()
          return true
        case 'chat:cancel': {
          // Active dictation takes top priority on Escape so user draft and running turns stay untouched.
          if (dictation.isActive) {
            pttActiveRef.current = false
            dictation.cancel()
            return true
          }
          // First Escape closes an open /btw card without ever cancelling a running main turn.
          if (btwOpen && onDismissBtw) {
            onDismissBtw()
            return true
          }
          if (running && onStop) { onStop(); return true }
          // Escape twice on an empty composer: the rewind picker (as in Claude Code).
          const now = Date.now()
          if (!value && onOpenRewind && now - lastEscapeAt.current < 800) {
            lastEscapeAt.current = 0
            onOpenRewind()
            return true
          }
          lastEscapeAt.current = now
          return false
        }
        case 'chat:btw': {
          if (onTriggerBtw) {
            onTriggerBtw()
            return true
          }
          const trimmed = value.trimStart()
          if (/^\/btw(?:\s|$)/i.test(trimmed)) {
            onChange(trimmed.replace(/^\/btw\s*/i, ''))
          } else {
            onChange(trimmed ? `/btw ${trimmed}` : '/btw ')
          }
          requestAnimationFrame(() => textareaRef.current?.focus())
          return true
        }
        case 'chat:submit':
          sendTyped()
          return true
        case 'chat:newline':
          // Shift+Enter already types a line break; any other key bound to it inserts one.
          if (event.key === 'Enter' && event.shiftKey) return false
          insertAtCaret('\n')
          return true
        case 'chat:sendNow':
          if (!value.trim()) return true
          if (running && onSendNow) onSendNow()
          else if (!running && canSend) onSubmit()
          return true
        case 'chat:modelPicker':
          if (!onOpenModelPicker) return false
          onOpenModelPicker()
          return true
        case 'chat:clearInput':
          onChange('')
          return true
        case 'history:previous':
          return recall(-1)
        case 'history:next':
          return recall(1)
        case 'history:search':
          if (history.length === 0) return false
          setHistorySearch({ query: '', skip: 0 })
          return true
        default:
          return false
      }
    })()
    if (handled) {
      event.preventDefault()
      event.stopPropagation()
    }
  }

  function onPaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const files = Array.from(event.clipboardData?.files ?? [])
    if (files.length > 0) {
      event.preventDefault()
      onAttach(files)
    }
  }

  function onDrop(event: DragEvent<HTMLFormElement>) {
    const files = Array.from(event.dataTransfer?.files ?? [])
    if (files.length > 0) {
      event.preventDefault()
      onAttach(files)
    }
  }

  function onDragOver(event: DragEvent<HTMLFormElement>) {
    if (event.dataTransfer?.types?.includes('Files')) event.preventDefault()
  }

  const sendDisabled = Boolean(disabled || !canSend || (!value.trim() && attachments.length === 0))

  const cliAccountOverview = cliAccountControl?.overview
  const cliAccountBusy = Boolean(cliAccountControl?.busy)
  const cliAccountRefreshQuotas = cliAccountControl?.onRefreshQuotas

  const mergedQuotaControl = useMemo<QuotaPopoverProps | undefined>(() => {
    if (!quotaControl) return undefined
    if (!cliAccountOverview) return quotaControl
    return {
      ...quotaControl,
      subscriptions: mergeSubscriptionsWithCliAccount(
        quotaControl.subscriptions,
        cliAccountOverview,
      ),
      loading: quotaControl.loading || cliAccountBusy,
      onRefreshCliQuotas: cliAccountRefreshQuotas,
    }
  }, [quotaControl, cliAccountOverview, cliAccountBusy, cliAccountRefreshQuotas])

  return (
    <form
      className={`composer${focused ? ' is-focused' : ''}${running ? ' is-running' : ''}${shellMode ? ' composer--shell' : ''}${btwMode ? ' composer--btw' : ''}${pulseFriendly ? ' composer--pulse-friendly' : ''}`}
      data-menu-open={pickerOpen || mentionPickerOpen ? 'true' : undefined}
      onSubmit={submit}
      onDrop={onDrop}
      onDragOver={onDragOver}
    >
      {showFloatingTodoBar && todos && <TodoBar todos={todos} isTurnRunning={Boolean(running)} className="mb-2" />}
      <div className="composer__surface orin-glass-composer">
        <label className="visually-hidden" htmlFor="composer-message">Mensagem</label>
        <AttachmentChips items={attachments} onRemove={onRemoveAttachment} />
        {historySearch && (
          <div className="composer__history-search" role="search">
            <label>
              <span className="composer__history-label">Buscar no histórico</span>
              <input autoFocus value={historySearch.query} aria-describedby="composer-history-match"
                onChange={(event) => setHistorySearch({ query: event.target.value, skip: 0 })} />
            </label>
            <p id="composer-history-match" className="composer__history-match" role="status">
              {historyMatch ?? (historySearch.query ? 'Nada encontrado.' : 'Digite para buscar; ctrl+r: mais antigo; Tab: usar; Enter: enviar.')}
            </p>
          </div>
        )}
        {shellMode && (
          <p className="composer__shell-badge" role="status">
            <span className="composer__shell-mark">!</span> Modo shell: Enter roda o comando na pasta da sessão, sem o modelo.
          </p>
        )}
        {btwMode && (
          <p className="composer__btw-badge" role="status" data-testid="composer-btw-badge">
            <span className="composer__btw-mark">/btw</span>
            <span>Pergunta paralela — usa o contexto atual sem entrar no histórico</span>
            {running && <span className="composer__btw-sub">· não interrompe o agente</span>}
          </p>
        )}
        {pickerOpen && (
          <CommandPicker
            commands={commands}
            skills={skills}
            builtins={builtinCommands}
            catalog={catalogCommands}
            query={commandQuery ?? ''}
            onSelect={(token) => {
              const builtin = builtinCommands.find((item) => item.name === token)
              setDismissed(true)
              if (builtin && !builtin.argumentHint && onRunCommand) { onRunCommand(`/${token}`); return }
              onChange(`/${token} `)
              requestAnimationFrame(() => textareaRef.current?.focus())
            }}
            onDismiss={() => setDismissed(true)}
          />
        )}
        {mentionPickerOpen && activeMention && (
          <FileMentionPicker
            files={availableMentionFiles}
            agents={mentionAgents}
            query={activeMention.query}
            loading={mentionLoading}
            onSelect={(filePath) => {
              const nextValue = applyFileMention(value, activeMention, filePath)
              onChange(nextValue)
              setMentionDismissed(true)
            }}
            onDismiss={() => setMentionDismissed(true)}
          />
        )}
        <SteeringQueueBanner
          running={running}
          queuedCount={queuedCount}
          queuedPreview={queuedPreview}
          disabled={disabled}
          onInterruptAndResend={onInterruptAndResend ?? (onSendNow ? () => onSendNow() : undefined)}
        />
        {dictation.isActive && (
          <div
            className={`composer__dictation-bar${dictation.status === 'recording' ? ' is-recording' : ''}`}
            data-testid="composer-dictation-bar"
          >
            <div className="composer__dictation-status">
              <span className="visually-hidden" role="status" aria-live="polite">
                {dictation.status === 'connecting'
                  ? 'Conectando'
                  : dictation.status === 'finalizing'
                    ? 'Finalizando'
                    : 'Gravando'}
              </span>
              <span
                aria-hidden="true"
                className={`composer__dictation-dot${dictation.status !== 'recording' ? ' is-busy' : ''}`}
              />
              <div className="composer__dictation-meter">
                <LevelMeter
                  level={dictation.micLevel}
                  bars={12}
                  showVerdict={false}
                  label="Nível do microfone no ditado"
                  disabled={dictation.status !== 'recording'}
                />
              </div>
              <span
                className="composer__dictation-timer"
                data-testid="composer-dictation-timer"
                aria-hidden="true"
              >
                {formatDictationDuration(dictation.elapsedMs)}
              </span>
            </div>
            <div className="composer__dictation-preview" data-testid="composer-dictation-preview">
              {dictation.previewText ? (
                <>
                  {dictation.committedText && <span>{dictation.committedText}</span>}
                  {dictation.committedText && dictation.interimText && ' '}
                  {dictation.interimText && (
                    <span className="composer__dictation-preview-interim">{dictation.interimText}</span>
                  )}
                </>
              ) : (
                <span className="composer__dictation-preview-placeholder">
                  {dictation.status === 'connecting'
                    ? 'Conectando microfone…'
                    : dictation.status === 'finalizing'
                      ? 'Finalizando transcrição…'
                      : dictation.effectiveLivePreview
                        ? 'Ouvindo…'
                        : 'Gravando ditado…'}
                </span>
              )}
            </div>
            <div className="composer__dictation-controls">
              <button
                type="button"
                data-testid="composer-dictation-cancel"
                className="composer__dictation-btn"
                title="Cancelar ditado (Esc)"
                onClick={() => {
                  pttActiveRef.current = false
                  dictation.cancel()
                }}
              >
                Cancelar
              </button>
              <button
                type="button"
                data-testid="composer-dictation-confirm"
                className="composer__dictation-btn composer__dictation-btn--primary"
                disabled={dictation.status === 'finalizing'}
                onClick={() => {
                  pttActiveRef.current = false
                  void dictation.stop()
                }}
              >
                {dictation.prefs.dictationAutoSend && canSend && !running ? 'Enviar' : 'Concluir'}
              </button>
            </div>
          </div>
        )}
        {!dictation.isActive && dictation.error && (
          <div
            className="composer__dictation-error"
            data-testid="composer-dictation-error"
            role="alert"
          >
            <div className="composer__dictation-error-copy">
              <span className="composer__dictation-error-msg">{dictation.error}</span>
              {dictation.errorHint && (
                <span className="composer__dictation-error-hint">{dictation.errorHint}</span>
              )}
            </div>
            <div className="composer__dictation-error-actions">
              <button
                type="button"
                className="composer__dictation-btn"
                onClick={() => {
                  dictation.dismissError()
                  if (onOpenVoiceSettings) {
                    onOpenVoiceSettings()
                  } else if (typeof window !== 'undefined') {
                    window.dispatchEvent(new CustomEvent('orin:open-voice-settings'))
                  }
                }}
              >
                Configurações de voz
              </button>
              <button
                type="button"
                className="composer__dictation-btn"
                aria-label="Dispensar erro de ditado"
                onClick={dictation.dismissError}
              >
                Fechar
              </button>
            </div>
          </div>
        )}
        <textarea
          id="composer-message"
          ref={textareaRef}
          className="composer__input"
          value={value}
          rows={1}
          placeholder={placeholder}
          disabled={disabled}
          onChange={(event) => {
            setCaretPosition(event.target.selectionStart ?? event.target.value.length)
            onChange(event.target.value)
          }}
          onSelect={(event) => {
            const target = event.currentTarget
            setCaretPosition(target.selectionStart ?? target.value.length)
          }}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
        />
        <div className="composer__bar">
          <div className="composer__settings">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              hidden
              onChange={(event) => {
                const files = Array.from(event.target.files ?? [])
                if (files.length > 0) onAttach(files)
                event.target.value = ''
              }}
            />
            <button
              type="button"
              className="composer__attach"
              aria-label="Anexar arquivos"
              onClick={() => fileInputRef.current?.click()}
            >
              <svg aria-hidden="true" viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
                <path d="M10.7 4.3 5.4 9.6a2 2 0 1 0 2.8 2.8l5.1-5.1a3.4 3.4 0 1 0-4.8-4.8L3.3 7.7" />
              </svg>
            </button>
            {modeSwitch ? (
              <div
                className="composer__mode-switch"
                role="group"
                aria-label="Modo da conversa"
                data-testid="home-mode-toggle"
              >
                <button
                  type="button"
                  data-testid="home-mode-chat"
                  aria-pressed={modeSwitch.mode === 'chat'}
                  className={`composer__mode-pill${modeSwitch.mode === 'chat' ? ' is-active' : ''}`}
                  onClick={() => {
                    setInternalAutoMode('chat')
                    modeSwitch.onModeChange('chat')
                  }}
                >
                  <span>Chat</span>
                </button>
                <button
                  type="button"
                  data-testid="home-mode-code"
                  aria-pressed={modeSwitch.mode === 'code'}
                  className={`composer__mode-pill composer__mode-pill--code${modeSwitch.mode === 'code' ? ' is-active' : ''}`}
                  onClick={() => {
                    setInternalAutoMode('code')
                    modeSwitch.onModeChange('code')
                  }}
                >
                  <span aria-hidden="true">&gt;_</span>
                  <span>Orin Code</span>
                </button>
              </div>
            ) : showCodeModeToggle ? (
              <button
                type="button"
                className={`composer__code${effectiveCodeMode === 'code' ? ' is-active' : ''}`}
                aria-pressed={effectiveCodeMode === 'code'}
                aria-label={effectiveCodeMode === 'code' ? 'Desativar Modo Code' : 'Ativar Modo Code'}
                title={effectiveCodeMode === 'code' ? 'Modo Code ativo' : 'Ativar Modo Code'}
                onClick={() => {
                  const next = effectiveCodeMode === 'code' ? 'auto' : 'code'
                  setInternalAutoMode(next === 'code' ? 'code' : 'chat')
                  onCodeModeChange?.(next)
                }}
              >
                <span aria-hidden="true">&lt;/&gt;</span>
                <span>Code</span>
              </button>
            ) : null}
            {sessionContext ? (
              <SessionContextPopover
                {...sessionContext}
                mode={sessionContext.mode ?? (effectiveCodeMode === 'code' ? 'code' : 'chat')}
                permissionMode={activePermissionMode}
                onPermissionModeChange={changePermissionMode}
                worktreeIsolated={activeWorktreeIsolated}
                onWorktreeIsolatedChange={changeWorktreeIsolated}
                worktreeBranch={sessionContext.worktreeBranch ?? worktreeBranch}
                disabled={disabled}
              />
            ) : effectiveCodeMode === 'code' ? (
              <>
                <button
                  type="button"
                  className="composer__permission-pill composer__permission-mode composer__permission-pill--compact"
                  data-testid="code-permission-mode-pill"
                  data-permission-mode={activePermissionMode}
                  aria-label="Modo de permissão do Code"
                  title={formatPermissionModeTitle(activePermissionMode)}
                  onClick={() => stepPermissionMode()}
                  {...protectedPermissionPill}
                >
                  <PermissionModeIcon mode={activePermissionMode} />
                  <span>{formatPermissionModePill(activePermissionMode)}</span>
                </button>
                <select
                  className="visually-hidden"
                  data-testid="code-permission-mode-select"
                  aria-label="Selecionar modo de permissão do Code"
                  tabIndex={-1}
                  value={activePermissionMode}
                  onChange={(event) => changePermissionMode(event.target.value as CodePermissionMode)}
                >
                  <option value="ask_permissions">Pedir permissão</option>
                  <option value="accept_edits">Aceitar edições</option>
                  <option value="plan_mode">Modo Plano</option>
                  <option value="full_autonomy">Sem restrições</option>
                </select>
                <button
                  type="button"
                  className={`composer__worktree${activeWorktreeIsolated ? ' is-active' : ''}`}
                  data-testid="code-worktree-toggle"
                  aria-pressed={activeWorktreeIsolated}
                  aria-label={activeWorktreeIsolated ? 'Desativar Worktree isolado' : 'Ativar Worktree isolado'}
                  title={
                    activeWorktreeIsolated
                      ? `Worktree isolado ativo${worktreeBranch ? ` (${worktreeBranch})` : ''}`
                      : 'Isolar sessão em um Git Worktree (.orin/worktrees/)'
                  }
                  onClick={() => changeWorktreeIsolated(!activeWorktreeIsolated)}
                >
                  <GitBranchIcon />
                  <span>{activeWorktreeIsolated && worktreeBranch ? worktreeBranch : 'Worktree'}</span>
                </button>
              </>
            ) : null}
            {settings}
            {effortControl && (
              <EffortPicker
                {...effortControl}
                disabled={disabled || effortControl.disabled}
              />
            )}
            {agentMapControl && <AgentMapPopover {...agentMapControl} />}
            {subagentModeControl && (() => {
              const isBackground = subagentModeControl.mode === 'background'
              const hasStalled = (subagentModeControl.stalledSubagents ?? 0) > 0
              const hasRunning = (subagentModeControl.runningSubagents ?? 0) > 0
              const tooltip = isBackground
                ? 'Subagentes trabalham em segundo plano sem poluir o chat (clique para acompanhar no chat)'
                : 'Mostrando atividade dos subagentes no chat (clique para mudar para 2º plano)'
              return (
                <button
                  type="button"
                  className={`composer__subagent-mode${isBackground ? ' is-background' : ' is-inline'}${hasStalled ? ' has-alert' : ''}`}
                  data-testid="subagent-mode-toggle"
                  data-subagent-mode={subagentModeControl.mode}
                  aria-pressed={isBackground}
                  aria-label={isBackground ? 'Subagentes em 2º plano' : 'Subagentes no chat'}
                  title={tooltip}
                  disabled={disabled || subagentModeControl.loading}
                  onClick={subagentModeControl.onToggle}
                >
                  {(hasRunning || hasStalled) && (
                    <span className="composer__subagent-mode-dot" aria-hidden="true" />
                  )}
                  <span>{isBackground ? '2º plano' : 'No chat'}</span>
                </button>
              )
            })()}
            {cliAccountControl && (
              <CliAccountSwitcher
                {...cliAccountControl}
                disabled={disabled || cliAccountControl.disabled}
              />
            )}
            {mergedQuotaControl && (
              <QuotaPopover
                {...mergedQuotaControl}
                disabled={disabled || mergedQuotaControl.disabled}
              />
            )}
          </div>
          <div className="composer__actions">
            {hint && <span className="composer__hint" role="status" aria-live="polite">{hint}</span>}
            {onToggleLiveVoice && (
              <button
                type="button"
                data-testid="composer-live-voice-toggle"
                aria-pressed={isLiveVoiceActive}
                aria-label={isLiveVoiceActive ? 'Encerrar Conversa Live (Alt+L)' : 'Iniciar Conversa Live por voz (Alt+L)'}
                title="Conversa Live Full-Duplex (Alt+L)"
                onClick={onToggleLiveVoice}
                className={`composer__live-toggle${isLiveVoiceActive ? ' is-active' : ''}`}
              >
                <span aria-hidden="true">((•))</span>
                <span>LIVE</span>
              </button>
            )}
            <div className="composer__voice-anchor">
              <DictationQuickPopover
                open={dictationPopoverOpen}
                onClose={() => setDictationPopoverOpen(false)}
                anchorRef={micButtonRef}
                prefs={dictation.prefs}
                onUpdatePrefs={dictation.updatePrefs}
                activeProvider={dictation.activeProvider}
                capabilities={dictation.capabilities}
                onOpenVoiceSettings={onOpenVoiceSettings}
              />
              <button
                ref={micButtonRef}
                type="button"
                data-testid="composer-voice-dictation-button"
                aria-haspopup="dialog"
                aria-expanded={dictationPopoverOpen}
                aria-pressed={dictation.status === 'recording' || dictation.status === 'connecting'}
                aria-label={
                  dictation.status === 'recording'
                    ? 'Concluir ditado por voz'
                    : dictation.status === 'finalizing'
                      ? 'Finalizando ditado por voz'
                      : 'Ditar mensagem por voz (segure Alt+D ou botão direito para opções)'
                }
                title="Ditar mensagem por voz (Alt+D) · Botão direito para opções"
                disabled={disabled || dictation.status === 'finalizing'}
                onClick={() => {
                  setDictationPopoverOpen(false)
                  if (dictation.status === 'recording') {
                    pttActiveRef.current = false
                    void dictation.stop()
                  } else if (dictation.status === 'connecting') {
                    pttActiveRef.current = false
                    dictation.cancel()
                  } else {
                    void dictation.start(captureCaretAnchor())
                  }
                }}
                onContextMenu={(event) => {
                  event.preventDefault()
                  setDictationPopoverOpen((prev) => !prev)
                }}
                className={`composer__voice-button${
                  dictation.status === 'recording'
                    ? ' is-recording'
                    : dictation.status === 'connecting' || dictation.status === 'finalizing'
                      ? ' is-finalizing'
                      : ''
                }`}
              >
                <svg
                  aria-hidden="true"
                  viewBox="0 0 16 16"
                  width="15"
                  height="15"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.4"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <rect x="5.5" y="1.8" width="5" height="8.2" rx="2.5" />
                  <path d="M3.2 7.5a4.8 4.8 0 0 0 9.6 0" />
                  <path d="M8 12.3v2.2" />
                  <path d="M5.8 14.5h4.4" />
                </svg>
              </button>
            </div>
            {running && btwMode && (
              <button
                type="submit"
                className="composer__action composer__action--btw"
                data-testid="composer-btw-send"
                aria-label="Enviar pergunta paralela /btw"
                title="Enviar pergunta paralela /btw (Enter)"
                disabled={disabled || !canSend}
              >
                <svg
                  aria-hidden="true"
                  viewBox="0 0 16 16"
                  width="15"
                  height="15"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M14.5 1.5 7.2 8.8" />
                  <path d="m14.5 1.5-4.6 13-2.7-5.7-5.7-2.7 13-4.6Z" />
                </svg>
              </button>
            )}
            {running && !btwMode && !slashText && !shellMode && onQueue && (value.trim().length > 0 || attachments.length > 0) && (
              <button
                type="button"
                className="composer__action composer__action--send composer__action--queue"
                data-testid="composer-queue-send"
                aria-label="Enfileirar mensagem"
                title="Enviar para a fila (Enter)"
                disabled={disabled || !canSend}
                onClick={() => {
                  if (!disabled && canSend) onQueue()
                }}
              >
                <svg
                  aria-hidden="true"
                  viewBox="0 0 16 16"
                  width="15"
                  height="15"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M14.5 1.5 7.2 8.8" />
                  <path d="m14.5 1.5-4.6 13-2.7-5.7-5.7-2.7 13-4.6Z" />
                </svg>
              </button>
            )}
            <AnimatePresence mode="wait" initial={false}>
              {running ? (
                <motion.button
                  key="stop"
                  type="button"
                  className="composer__action composer__action--stop"
                  onClick={onStop}
                  aria-label="Parar execução"
                  initial={reduced ? false : { scale: 0.7, opacity: 0, rotate: -25 }}
                  animate={{ scale: 1, opacity: 1, rotate: 0 }}
                  exit={reduced ? { opacity: 0 } : { scale: 0.7, opacity: 0, rotate: 25 }}
                  transition={{ duration: 0.18, ease: 'easeOut' }}
                >
                  <span aria-hidden="true" className="composer__stop-glyph" />
                </motion.button>
              ) : (
                <motion.button
                  key="send"
                  type="submit"
                  className="composer__action composer__action--send"
                  aria-label="Enviar mensagem"
                  disabled={sendDisabled}
                  style={{ opacity: sendDisabled ? 0.32 : 1 }}
                  initial={reduced ? false : { scale: 0.7, opacity: 0, rotate: 25 }}
                  animate={{ scale: 1, opacity: sendDisabled ? 0.32 : 1, rotate: 0 }}
                  exit={reduced ? { opacity: 0 } : { scale: 0.7, opacity: 0, rotate: -25 }}
                  transition={{ duration: 0.18, ease: 'easeOut' }}
                >
                  <svg
                    data-testid="composer-send-icon"
                    aria-hidden="true"
                    viewBox="0 0 16 16"
                    width="15"
                    height="15"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M14.5 1.5 7.2 8.8" />
                    <path d="m14.5 1.5-4.6 13-2.7-5.7-5.7-2.7 13-4.6Z" />
                  </svg>
                </motion.button>
              )}
            </AnimatePresence>
          </div>
        </div>
      </div>
      {dictation.notice && (
        <p className="composer__notice" data-testid="composer-dictation-notice" role="status" aria-live="polite">
          {dictation.notice}
        </p>
      )}
      {notice && <p className="composer__notice" role="status" aria-live="polite">{notice}</p>}
      {error && <p className="composer__error" role="alert">{error}</p>}
    </form>
  )
}
