import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { motion } from 'motion/react'
import type { ApiClient } from '../../api/client'
import { listProjects, type Project } from '../../api/projects'
import {
  createPulse,
  listPulseTemplates,
  type CreatePulseInput,
  type PulseInstance,
  type PulseTemplate,
} from '../../api/pulses'
import { useTheme } from '../../app/ThemeContext'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import {
  PulseAvatar,
  resolvePulseAvatarIdentity,
} from '../../components/PulseAvatar'
import { LANGUAGE_PRESETS, useI18n } from '../../i18n'
import { motionTransition, ORIN_SPRING_SHEET } from '../../styles/motion'
import { emitPulseUpdatedEvent } from './pulseNavigation'
import './pulseWorkspace.css'

export type CreatePulseModalProps = {
  isOpen: boolean
  client: ApiClient
  onClose: () => void
  onCreated: (pulse: PulseInstance) => void
}

type CreatePulseTab = 'templates' | 'prompt'

const EXPLICIT_LANGUAGE_PRESETS = LANGUAGE_PRESETS.filter((preset) => preset.code !== 'auto')

export function CreatePulseModal({
  isOpen,
  client,
  onClose,
  onCreated,
}: CreatePulseModalProps) {
  const { t } = useI18n()
  const { reduceMotion } = useTheme()
  const titleId = useId()

  const [activeTab, setActiveTab] = useState<CreatePulseTab>('templates')
  const [templates, setTemplates] = useState<PulseTemplate[]>([])
  const [loadingTemplates, setLoadingTemplates] = useState<boolean>(false)
  const [selectedTemplateId, setSelectedTemplateId] = useState<string | null>(null)
  const [projects, setProjects] = useState<Project[]>([])
  const [selectedProjectIds, setSelectedProjectIds] = useState<string[]>([])
  const [displayName, setDisplayName] = useState<string>('')
  const [fromPrompt, setFromPrompt] = useState<string>('')
  const [responseLanguage, setResponseLanguage] = useState<string>('')
  const [submitting, setSubmitting] = useState<boolean>(false)
  const [hasError, setHasError] = useState<boolean>(false)

  const restoreFocusRef = useRef<HTMLElement | null>(null)
  const sheetRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!isOpen) return

    restoreFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null

    const controller = new AbortController()
    let active = true

    void Promise.resolve().then(async () => {
      if (!active) return
      setLoadingTemplates(true)
      try {
        const items = await listPulseTemplates(client, controller.signal)
        if (!active || controller.signal.aborted) return
        setTemplates(items)
        setSelectedTemplateId((prev) =>
          prev && items.some((tpl) => tpl.template_id === prev)
            ? prev
            : (items[0]?.template_id ?? null),
        )
      } catch {
        // Fail-open when templates cannot be loaded
      } finally {
        if (active) setLoadingTemplates(false)
      }
    })

    void listProjects(client)
      .then((res) => {
        if (!active) return
        setProjects(res.items.filter((project) => !project.archived_at))
      })
      .catch(() => {
        // Fail-open when projects cannot be loaded
      })

    const handleKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        onClose()
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    sheetRef.current?.focus()

    return () => {
      active = false
      controller.abort()
      document.removeEventListener('keydown', handleKeyDown)
      const previous = restoreFocusRef.current
      if (previous && document.contains(previous)) {
        previous.focus()
      }
    }
  }, [isOpen, client, onClose])

  if (!isOpen) {
    return null
  }

  const toggleProject = (projectId: string) => {
    setSelectedProjectIds((prev) =>
      prev.includes(projectId)
        ? prev.filter((id) => id !== projectId)
        : [...prev, projectId],
    )
  }

  const canSubmit =
    !submitting &&
    (activeTab === 'templates'
      ? Boolean(selectedTemplateId)
      : fromPrompt.trim().length > 0)

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canSubmit) return

    setSubmitting(true)
    setHasError(false)

    const payload: CreatePulseInput = {
      response_language: responseLanguage === '' ? null : responseLanguage,
      scoped_project_ids: selectedProjectIds,
    }

    const trimmedName = displayName.trim()
    if (trimmedName) {
      payload.display_name = trimmedName
    }

    if (activeTab === 'templates' && selectedTemplateId) {
      payload.template_id = selectedTemplateId
    } else {
      payload.from_prompt = fromPrompt.trim()
    }

    try {
      const created = await createPulse(client, payload)
      emitPulseUpdatedEvent({
        action: 'created',
        pulse_id: created.pulse_id,
      })
      setDisplayName('')
      setFromPrompt('')
      setSelectedProjectIds([])
      setResponseLanguage('')
      onCreated(created)
      onClose()
    } catch {
      setHasError(true)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      className="pulse-modal-backdrop"
      data-testid="create-pulse-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose()
        }
      }}
    >
      <motion.div
        ref={sheetRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="create-pulse-modal"
        className="orin-glass-sheet pulse-modal-sheet"
        initial={reduceMotion ? false : { opacity: 0, scale: 0.96, y: 12 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        transition={motionTransition(ORIN_SPRING_SHEET, reduceMotion)}
      >
        <header className="pulse-modal__header">
          <div>
            <h2 id={titleId} className="pulse-modal__title">
              {t('pulse.create.title')}
            </h2>
            <p className="pulse-modal__subtitle">{t('pulse.create.subtitle')}</p>
          </div>
          <button
            type="button"
            className="orin-glass-button pulse-modal__close-btn"
            data-testid="create-pulse-close"
            aria-label={t('common.a11y.closeDialog')}
            onClick={onClose}
          >
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </header>

        <div className="pulse-modal__tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'templates'}
            className={`pulse-modal__tab${
              activeTab === 'templates' ? ' pulse-modal__tab--active' : ''
            }`}
            data-testid="create-pulse-tab-templates"
            onClick={() => {
              setActiveTab('templates')
              setHasError(false)
            }}
          >
            {t('pulse.create.tabTemplates')}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'prompt'}
            className={`pulse-modal__tab${
              activeTab === 'prompt' ? ' pulse-modal__tab--active' : ''
            }`}
            data-testid="create-pulse-tab-prompt"
            onClick={() => {
              setActiveTab('prompt')
              setHasError(false)
            }}
          >
            {t('pulse.create.tabPrompt')}
          </button>
        </div>

        <form
          onSubmit={(event) => {
            void handleSubmit(event)
          }}
          className="pulse-modal__field"
        >
          {activeTab === 'templates' ? (
            <div className="pulse-modal__field">
              {loadingTemplates && templates.length === 0 ? (
                <p className="pulse-modal__hint">{t('common.status.loading')}</p>
              ) : (
                <div className="pulse-modal__templates-grid">
                  {templates.map((template) => {
                    const isSelected = template.template_id === selectedTemplateId
                    const identity = resolvePulseAvatarIdentity(
                      template.mascot_family,
                      template.mascot_preset,
                    )
                    return (
                      <button
                        key={template.template_id}
                        type="button"
                        className={`pulse-modal__template-card${
                          isSelected ? ' pulse-modal__template-card--selected' : ''
                        }`}
                        data-testid={`create-pulse-template-${template.template_id}`}
                        aria-pressed={isSelected}
                        onClick={() => setSelectedTemplateId(template.template_id)}
                      >
                        <PulseAvatar
                          family={identity.family}
                          preset={identity.preset}
                          state="idle"
                          size={40}
                          reducedMotion={reduceMotion}
                          decorative
                        />
                        <span className="pulse-modal__template-body">
                          <span className="pulse-modal__template-name">
                            {template.display_name_default}
                          </span>
                          <span className="pulse-modal__template-role">
                            {template.role_summary}
                          </span>
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}
            </div>
          ) : (
            <div className="pulse-modal__field">
              <label className="pulse-modal__label" htmlFor="create-pulse-prompt-textarea">
                {t('pulse.create.promptLabel')}
              </label>
              <textarea
                id="create-pulse-prompt-textarea"
                className="pulse-modal__textarea"
                data-testid="create-pulse-prompt-input"
                placeholder={t('pulse.create.promptPlaceholder')}
                value={fromPrompt}
                onChange={(event) => setFromPrompt(event.target.value)}
              />
              <p className="pulse-modal__hint">{t('pulse.create.promptHint')}</p>
            </div>
          )}

          <div className="pulse-modal__field">
            <label className="pulse-modal__label" htmlFor="create-pulse-name-field">
              {t('pulse.create.nameLabel')}
            </label>
            <input
              id="create-pulse-name-field"
              type="text"
              className="pulse-modal__input"
              data-testid="create-pulse-name-input"
              placeholder={t('pulse.create.namePlaceholder')}
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </div>

          <div className="pulse-modal__field">
            <label className="pulse-modal__label" htmlFor="create-pulse-language-field">
              {t('pulse.create.languageLabel')}
            </label>
            <select
              id="create-pulse-language-field"
              className="pulse-modal__select"
              data-testid="create-pulse-language-select"
              value={responseLanguage}
              onChange={(event) => setResponseLanguage(event.target.value)}
            >
              <option value="">{t('pulse.create.inheritLanguage')}</option>
              <option value="auto">{t('common.language.autoMatch')}</option>
              {EXPLICIT_LANGUAGE_PRESETS.map((preset) => (
                <option key={preset.code} value={preset.code}>
                  {preset.nativeLabel}
                </option>
              ))}
            </select>
          </div>

          {projects.length > 0 ? (
            <div className="pulse-modal__field">
              <span className="pulse-modal__label">{t('pulse.create.projectsLabel')}</span>
              <div className="pulse-modal__projects">
                {projects.map((project) => {
                  const selected = selectedProjectIds.includes(project.project_id)
                  return (
                    <button
                      key={project.project_id}
                      type="button"
                      className={`orin-glass-pill pulse-modal__project-chip${
                        selected ? ' pulse-modal__project-chip--selected' : ''
                      }`}
                      data-testid={`create-pulse-project-${project.project_id}`}
                      aria-pressed={selected}
                      onClick={() => toggleProject(project.project_id)}
                    >
                      {project.name}
                    </button>
                  )
                })}
              </div>
              <p className="pulse-modal__hint">{t('pulse.create.allProjectsHint')}</p>
            </div>
          ) : null}

          {hasError ? (
            <div className="pulse-modal__error" role="alert" data-testid="create-pulse-error">
              {t('pulse.create.error')}
            </div>
          ) : null}

          <footer className="pulse-modal__footer">
            <button
              type="button"
              className="orin-glass-button"
              onClick={onClose}
            >
              {t('common.actions.cancel')}
            </button>
            <button
              type="submit"
              className="orin-glass-button orin-glass-button--primary"
              data-testid="create-pulse-submit"
              disabled={!canSubmit}
            >
              {submitting ? t('pulse.create.creating') : t('pulse.create.createButton')}
            </button>
          </footer>
        </form>
      </motion.div>
    </div>
  )
}
