import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import {
  getUserPreferences,
  saveUserPreferences,
  type ExperienceMode,
  type UserPreferencesRecord,
} from '../api/auth'
import type { ApiClient } from '../api/client'
import {
  DEFAULT_PREFERRED_LANGUAGE,
  DEFAULT_UI_LOCALE,
  normalizeUiLocale,
  readStoredUiLocale,
  sanitizePreferredLanguage,
  useI18n,
  type UiLocale,
} from '../i18n'
import { useSession } from './useSession'

export const PREFERRED_LANGUAGE_STORAGE_KEY = 'orin.user.preferredLanguage'
export const EXPERIENCE_MODE_STORAGE_KEY = 'orin.user.experienceMode'
export const DISPLAY_NAME_STORAGE_KEY = 'orin.user.displayName'
export const DEVELOPER_SIGNAL_STORAGE_KEY = 'orin.experience.devSignal'

export type ResolvedExperienceMode = 'standard' | 'developer'

export type UpdateUserPreferencesPatch = {
  displayName?: string
  uiLocale?: UiLocale
  preferredLanguage?: string
  experienceMode?: ExperienceMode
}

export type UpdateUserPreferencesOptions = {
  skipRemote?: boolean
}

export type UserPreferencesContextValue = {
  uiLocale: UiLocale
  preferredLanguage: string
  experienceMode: ExperienceMode
  resolvedExperienceMode: ResolvedExperienceMode
  hasDeveloperSignal: boolean
  displayName: string
  loading: boolean
  markDeveloperSignal: () => void
  updateUserPreferences: (
    patch: UpdateUserPreferencesPatch,
    options?: UpdateUserPreferencesOptions,
  ) => Promise<void>
}

function readStorage(key: string): string | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    const raw = window.localStorage.getItem(key)
    return raw && raw.trim() ? raw.trim() : null
  } catch {
    return null
  }
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, value)
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

function parseStoredExperienceMode(raw: string | null): ExperienceMode | null {
  if (raw === 'auto' || raw === 'standard' || raw === 'developer') return raw
  return null
}

function readStoredDeveloperSignal(): boolean {
  return readStorage(DEVELOPER_SIGNAL_STORAGE_KEY) === 'true'
}

export function resolveExperienceModeValue(
  mode: ExperienceMode,
  hasDeveloperSignal: boolean,
): ResolvedExperienceMode {
  if (mode === 'developer') return 'developer'
  if (mode === 'standard') return 'standard'
  return hasDeveloperSignal ? 'developer' : 'standard'
}

const DEFAULT_USER_PREFERENCES_CONTEXT: UserPreferencesContextValue = {
  uiLocale: DEFAULT_UI_LOCALE,
  preferredLanguage: DEFAULT_PREFERRED_LANGUAGE,
  experienceMode: 'auto',
  resolvedExperienceMode: 'standard',
  hasDeveloperSignal: false,
  displayName: '',
  loading: false,
  markDeveloperSignal: () => undefined,
  updateUserPreferences: async () => undefined,
}

export const UserPreferencesContext = createContext<UserPreferencesContextValue>(
  DEFAULT_USER_PREFERENCES_CONTEXT,
)

export type UserPreferencesProviderProps = {
  children: ReactNode
  client?: ApiClient
}

export function UserPreferencesProvider({ children, client }: UserPreferencesProviderProps) {
  const session = useSession()
  const { locale: uiLocale, setLocale } = useI18n()

  const [preferredLanguage, setPreferredLanguage] = useState<string>(() => {
    const stored = readStorage(PREFERRED_LANGUAGE_STORAGE_KEY)
    if (stored) return sanitizePreferredLanguage(stored)
    if (session.user?.preferredLanguage) {
      return sanitizePreferredLanguage(session.user.preferredLanguage)
    }
    return DEFAULT_PREFERRED_LANGUAGE
  })

  const [experienceMode, setExperienceMode] = useState<ExperienceMode>(() => {
    const stored = parseStoredExperienceMode(readStorage(EXPERIENCE_MODE_STORAGE_KEY))
    if (stored) return stored
    if (session.user?.experienceMode) return session.user.experienceMode
    return 'auto'
  })

  const [hasDeveloperSignal, setHasDeveloperSignal] = useState<boolean>(() =>
    readStoredDeveloperSignal(),
  )

  const [displayName, setDisplayName] = useState<string>(() => {
    const stored = readStorage(DISPLAY_NAME_STORAGE_KEY)
    if (stored) return stored
    if (session.user?.displayName) return session.user.displayName
    return ''
  })

  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const localEditsRef = useRef<Set<keyof UpdateUserPreferencesPatch>>(new Set())
  const fetchKey = client ? (session.user?.userId ?? '__local__') : null
  const loading = Boolean(fetchKey && loadedKey !== fetchKey)

  const mergeIncomingPreferences = useCallback(
    (incoming: Partial<UserPreferencesRecord>) => {
      // Precedence for ui_locale: localStorage['orin.ui.locale'] > session/backend > browser.
      if (
        incoming.uiLocale &&
        !readStoredUiLocale() &&
        !localEditsRef.current.has('uiLocale')
      ) {
        setLocale(normalizeUiLocale(incoming.uiLocale), { persist: false })
      }

      // Never overwrite a non-empty localStorage choice with null/empty from local backend.
      if (
        incoming.preferredLanguage &&
        incoming.preferredLanguage.trim() &&
        !readStorage(PREFERRED_LANGUAGE_STORAGE_KEY) &&
        !localEditsRef.current.has('preferredLanguage')
      ) {
        setPreferredLanguage(sanitizePreferredLanguage(incoming.preferredLanguage))
      }

      if (
        incoming.experienceMode &&
        !parseStoredExperienceMode(readStorage(EXPERIENCE_MODE_STORAGE_KEY)) &&
        !localEditsRef.current.has('experienceMode')
      ) {
        setExperienceMode(incoming.experienceMode)
      }

      if (
        incoming.displayName &&
        incoming.displayName.trim() &&
        !readStorage(DISPLAY_NAME_STORAGE_KEY) &&
        !localEditsRef.current.has('displayName')
      ) {
        setDisplayName(incoming.displayName.trim())
      }
    },
    [setLocale],
  )

  // Synchronize from SessionContext.user when available (server mode).
  useEffect(() => {
    if (!session.user) return
    mergeIncomingPreferences({
      displayName: session.user.displayName || null,
      uiLocale: session.user.uiLocale ?? null,
      preferredLanguage: session.user.preferredLanguage ?? null,
      experienceMode: session.user.experienceMode ?? null,
    })
  }, [session.user, mergeIncomingPreferences])

  // Fetch /v1/auth/preferences on mount / user change (fail-open).
  useEffect(() => {
    if (!client || !fetchKey) return
    let active = true
    const controller = new AbortController()

    getUserPreferences(client, controller.signal)
      .then((response) => {
        if (!active) return
        mergeIncomingPreferences(response.preferences)
      })
      .catch(() => {
        // Fail-open: preserve localStorage/session defaults when backend is unreachable.
      })
      .finally(() => {
        if (active) setLoadedKey(fetchKey)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [client, fetchKey, mergeIncomingPreferences])

  const markDeveloperSignal = useCallback(() => {
    writeStorage(DEVELOPER_SIGNAL_STORAGE_KEY, 'true')
    setHasDeveloperSignal(true)
  }, [])

  const updateUserPreferences = useCallback(
    async (patch: UpdateUserPreferencesPatch, options?: UpdateUserPreferencesOptions) => {
      const apiInput: {
        displayName?: string
        uiLocale?: string
        preferredLanguage?: string
        experienceMode?: ExperienceMode
      } = {}

      if (patch.uiLocale !== undefined) {
        const normalized = normalizeUiLocale(patch.uiLocale)
        localEditsRef.current.add('uiLocale')
        setLocale(normalized, { persist: true })
        apiInput.uiLocale = normalized
      }

      if (patch.preferredLanguage !== undefined) {
        const sanitized = sanitizePreferredLanguage(patch.preferredLanguage)
        localEditsRef.current.add('preferredLanguage')
        writeStorage(PREFERRED_LANGUAGE_STORAGE_KEY, sanitized)
        setPreferredLanguage(sanitized)
        apiInput.preferredLanguage = sanitized
      }

      if (patch.experienceMode !== undefined) {
        localEditsRef.current.add('experienceMode')
        writeStorage(EXPERIENCE_MODE_STORAGE_KEY, patch.experienceMode)
        setExperienceMode(patch.experienceMode)
        apiInput.experienceMode = patch.experienceMode
      }

      if (patch.displayName !== undefined) {
        const cleaned = patch.displayName.trim()
        localEditsRef.current.add('displayName')
        if (cleaned) {
          writeStorage(DISPLAY_NAME_STORAGE_KEY, cleaned)
        }
        setDisplayName(cleaned)
        if (cleaned) {
          apiInput.displayName = cleaned
        }
      }

      if (client && !options?.skipRemote && Object.keys(apiInput).length > 0) {
        try {
          await saveUserPreferences(client, apiInput)
        } catch {
          // Keep optimistic local preferences if backend sync fails.
        }
      }
    },
    [client, setLocale],
  )

  const resolvedExperienceMode = useMemo<ResolvedExperienceMode>(
    () => resolveExperienceModeValue(experienceMode, hasDeveloperSignal),
    [experienceMode, hasDeveloperSignal],
  )

  const value = useMemo<UserPreferencesContextValue>(
    () => ({
      uiLocale,
      preferredLanguage,
      experienceMode,
      resolvedExperienceMode,
      hasDeveloperSignal,
      displayName,
      loading,
      markDeveloperSignal,
      updateUserPreferences,
    }),
    [
      uiLocale,
      preferredLanguage,
      experienceMode,
      resolvedExperienceMode,
      hasDeveloperSignal,
      displayName,
      loading,
      markDeveloperSignal,
      updateUserPreferences,
    ],
  )

  return (
    <UserPreferencesContext.Provider value={value}>
      {children}
    </UserPreferencesContext.Provider>
  )
}

export function useUserPreferences(): UserPreferencesContextValue {
  return useContext(UserPreferencesContext)
}
