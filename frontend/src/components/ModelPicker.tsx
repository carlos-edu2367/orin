import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Link } from 'react-router-dom'
import { customProviderLabel } from '../api/customProviders'
import {
  AUTO_MODEL_ID,
  AUTO_PROVIDER,
  type ProviderModel,
  type ProviderName,
  type SelectionProvider,
} from '../api/providers'
import { useI18n } from '../i18n'
import { isKeyboardCaptureEvent } from '../features/keybindings/keyboardCapture'

/**
 * Orin's loop is tool-driven, so a model that cannot call tools cannot run a
 * turn. Ollama is the first provider to report this per model; a provider
 * that reports no capabilities at all says nothing either way, and its
 * models are left unmarked rather than wrongly accused.
 */
function lacksToolSupport(model: ProviderModel): boolean {
  return model.capabilities.length > 0 && !model.capabilities.includes('tools')
}

function isChatCapableModel(model: ProviderModel): boolean {
  return model.output_modalities.length === 0 || model.output_modalities.includes('text')
}

const AUTO_DESCRIPTION =
  'Escolhe automaticamente o melhor modelo disponível dos seus providers ou do Shared AI Pool do servidor.'

export type ModelPickerProps = {
  providers: ProviderName[]
  provider: SelectionProvider
  onProviderChange: (provider: SelectionProvider) => void
  models: ProviderModel[]
  modelId: string
  onModelChange: (modelId: string) => void
  onSelectAuto?: () => void
  sharedPoolReady?: boolean
  allowAuto?: boolean
  loading?: boolean
  failed?: boolean
  disabled?: boolean
  variant?: 'split' | 'unified'
  /** Compact Liquid Glass header mode: displays localized Orin Auto without redundant split label. */
  compactAutoLabel?: boolean
  /** W7: bumped by /model and the chat:modelPicker key to open the model list from outside. */
  openSignal?: number
}

/**
 * Provider and model selector.
 *
 * In `unified` mode (used in CanvasHeader), provider and model sit side-by-side
 * inside a single cohesive pill frame and the model popover includes quick
 * provider tabs. Both triggers keep their accessible button labels so keyboard
 * users and existing tests can open either list directly.
 */
export function ModelPicker(props: ModelPickerProps) {
  const { t } = useI18n()
  const variant = props.variant ?? 'unified'
  const compactAutoLabel = Boolean(props.compactAutoLabel)
  const showAuto = props.allowAuto !== false
  const isAutoSelected = props.provider === AUTO_PROVIDER && props.modelId === AUTO_MODEL_ID
  const orinAutoLabel = t('header.modelPill.orinAuto')
  const autoOptionTitle = compactAutoLabel ? orinAutoLabel : 'Auto (Smart)'
  const sharedPoolBadge = compactAutoLabel ? t('header.modelPill.sharedPoolActive') : 'Shared Pool pronto'
  const [open, setOpen] = useState<'provider' | 'model' | null>(null)
  const [query, setQuery] = useState('')
  const [lastOpenSignal, setLastOpenSignal] = useState(props.openSignal ?? 0)
  if ((props.openSignal ?? 0) !== lastOpenSignal) {
    // Adjusted during render (React's documented pattern), not in an effect.
    setLastOpenSignal(props.openSignal ?? 0)
    if ((props.openSignal ?? 0) > lastOpenSignal && !props.disabled) { setQuery(''); setOpen('model') }
  }
  const containerRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const reduced = useReducedMotion()

  useEffect(() => {
    if (open === 'model') {
      searchInputRef.current?.focus({ preventScroll: true })
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(null)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setOpen(null)
      }
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  function handleContainerKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      setOpen(null)
    }
  }

  function handleSelectAuto() {
    if (props.onSelectAuto) {
      props.onSelectAuto()
    } else {
      props.onProviderChange(AUTO_PROVIDER)
      props.onModelChange(AUTO_MODEL_ID)
    }
    setOpen(null)
  }

  const chatModels = useMemo(() => props.models.filter(isChatCapableModel), [props.models])
  const selected = useMemo(() => chatModels.find((model) => model.model_id === props.modelId), [chatModels, props.modelId])
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    const ranked = [...chatModels].sort((a, b) =>
      Number(lacksToolSupport(a)) - Number(lacksToolSupport(b)) || Number(b.is_favorite) - Number(a.is_favorite))
    if (!needle) return ranked.slice(0, 60)
    return ranked.filter((model) => `${model.display_name} ${model.model_id}`.toLowerCase().includes(needle)).slice(0, 60)
  }, [chatModels, query])

  const autoMatchesQuery = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return true
    return 'auto smart orin shared pool'.includes(needle)
  }, [query])

  const panelMotion = reduced
    ? { initial: false as const, animate: { opacity: 1 }, exit: { opacity: 0 } }
    : { initial: { opacity: 0, y: 6, scale: 0.98 }, animate: { opacity: 1, y: 0, scale: 1 }, exit: { opacity: 0, y: 4, scale: 0.98 } }

  const modelTriggerLabel = props.loading
    ? t('common.status.loading')
    : isAutoSelected
      ? autoOptionTitle
      : selected?.display_name ?? (props.models.length === 0 ? t('header.modelPill.selectModel') : t('header.modelPill.selectModel'))

  const modelTriggerDisabled = props.disabled || (!showAuto && !props.sharedPoolReady && props.models.length === 0)
  const hideRedundantAutoProvider = compactAutoLabel && isAutoSelected && variant === 'unified'

  return (
    <div
      className={`model-picker model-picker--${variant}`}
      data-variant={variant}
      ref={containerRef}
      onKeyDown={handleContainerKeyDown}
    >
      <div className="model-picker__pill orin-glass-pill">
        <button
          type="button"
          className={`chip model-picker__segment model-picker__segment--provider${hideRedundantAutoProvider ? ' visually-hidden' : ''}`}
          data-testid="model-picker-provider-trigger"
          aria-label={`${t('header.modelPill.selectModel')}: ${props.provider === AUTO_PROVIDER ? orinAutoLabel : customProviderLabel(props.provider) || t('common.status.auto')}`}
          aria-haspopup="listbox"
          aria-expanded={open === 'provider'}
          disabled={props.disabled}
          onClick={() => setOpen((value) => (value === 'provider' ? null : 'provider'))}
        >
          <span className="chip__dot" aria-hidden="true" />
          <span className="model-picker__provider-text">
            {props.provider === AUTO_PROVIDER ? orinAutoLabel : customProviderLabel(props.provider)}
          </span>
          <span className="chip__caret" aria-hidden="true">⌄</span>
        </button>

        {variant === 'unified' && !hideRedundantAutoProvider && (
          <span className="model-picker__divider" aria-hidden="true">/</span>
        )}

        <button
          type="button"
          className="chip model-picker__segment model-picker__segment--model"
          data-testid="model-picker-model-trigger"
          aria-haspopup="listbox"
          aria-expanded={open === 'model'}
          disabled={modelTriggerDisabled}
          onClick={() => { setQuery(''); setOpen((value) => (value === 'model' ? null : 'model')) }}
        >
          {hideRedundantAutoProvider && <span className="chip__dot" aria-hidden="true" />}
          <span className="model-picker__model-text">{modelTriggerLabel}</span>
          <span className="chip__caret" aria-hidden="true">⌄</span>
        </button>
      </div>

      <AnimatePresence>
        {open === 'provider' && (
          <motion.ul className="picker-panel orin-glass-popover" role="listbox" aria-label="Providers" {...panelMotion} transition={{ duration: 0.16 }}>
            {showAuto && (
              <li key={AUTO_PROVIDER}>
                <button
                  type="button"
                  role="option"
                  aria-selected={props.provider === AUTO_PROVIDER}
                  className={props.provider === AUTO_PROVIDER ? 'picker-option picker-option--auto is-selected' : 'picker-option picker-option--auto'}
                  onClick={handleSelectAuto}
                >
                  <span className="picker-option__name">{autoOptionTitle}</span>
                  <span className="picker-option__desc">{AUTO_DESCRIPTION}</span>
                </button>
              </li>
            )}
            {props.providers.map((item) => (
              <li key={item}>
                <button
                  type="button"
                  role="option"
                  aria-selected={item === props.provider}
                  className={item === props.provider ? 'picker-option is-selected' : 'picker-option'}
                  onClick={() => { props.onProviderChange(item); setOpen(null) }}
                >
                  {customProviderLabel(item)}
                </button>
              </li>
            ))}
          </motion.ul>
        )}

        {open === 'model' && (
          <motion.div className="picker-panel picker-panel--models orin-glass-popover" {...panelMotion} transition={{ duration: 0.16 }}>
            {variant === 'unified' && (props.providers.length > 1 || showAuto) && (
              <div className="picker-provider-tabs" role="tablist" aria-label="Providers">
                {showAuto && (
                  <button
                    key={AUTO_PROVIDER}
                    type="button"
                    role="tab"
                    aria-selected={props.provider === AUTO_PROVIDER}
                    className={`picker-provider-tab${props.provider === AUTO_PROVIDER ? ' is-selected' : ''}`}
                    onClick={handleSelectAuto}
                  >
                    {autoOptionTitle}
                  </button>
                )}
                {props.providers.map((item) => (
                  <button
                    key={item}
                    type="button"
                    role="tab"
                    aria-selected={item === props.provider}
                    className={`picker-provider-tab${item === props.provider ? ' is-selected' : ''}`}
                    onClick={() => props.onProviderChange(item)}
                  >
                    {customProviderLabel(item)}
                  </button>
                ))}
              </div>
            )}
            <input
              ref={searchInputRef}
              className="picker-search"
              type="search"
              value={query}
              placeholder="Filtrar modelos"
              aria-label="Filtrar modelos"
              onChange={(event) => setQuery(event.target.value)}
            />
            {showAuto && autoMatchesQuery && (
              <button
                type="button"
                aria-pressed={isAutoSelected}
                className={isAutoSelected ? 'picker-option picker-option--auto is-selected' : 'picker-option picker-option--auto'}
                data-testid="model-picker-auto-option"
                onClick={handleSelectAuto}
              >
                <span className="picker-option__name">{autoOptionTitle}</span>
                <span className="picker-option__desc">{AUTO_DESCRIPTION}</span>
                {props.sharedPoolReady && (
                  <span className="picker-option__meta">{sharedPoolBadge}</span>
                )}
              </button>
            )}
            <ul role="listbox" aria-label="Modelos disponíveis">
              {filtered.map((model) => (
                <li key={model.model_id}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={model.model_id === props.modelId && !isAutoSelected}
                    className={model.model_id === props.modelId && !isAutoSelected ? 'picker-option is-selected' : 'picker-option'}
                    onClick={() => { props.onModelChange(model.model_id); setOpen(null) }}
                  >
                    <span className="picker-option__name">{model.is_favorite && <span aria-label="favorito">★</span>}{model.display_name}</span>
                    {model.context_window ? <span className="picker-option__meta">{Math.round(model.context_window / 1000)}k</span> : null}
                    {lacksToolSupport(model) ? <span className="picker-option__meta picker-option__meta--warn" title="Este modelo não chama ferramentas; o Orin não consegue executar um turno com ele.">sem ferramentas</span> : null}
                  </button>
                </li>
              ))}
              {filtered.length === 0 && !(showAuto && autoMatchesQuery) && (
                <li className="picker-empty">Nenhum modelo corresponde a “{query}”.</li>
              )}
            </ul>
          </motion.div>
        )}
      </AnimatePresence>

      {!props.loading && props.models.length === 0 && !isAutoSelected && !props.sharedPoolReady && (
        <Link className="chip chip--action" to="/providers">
          {props.failed ? 'Catálogo indisponível · revisar' : 'Configurar provider'}
        </Link>
      )}
    </div>
  )
}
