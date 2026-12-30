import { ApiError } from '../../api/errors'
import type { CliSetupTestResult, ProviderName } from '../../api/providers'
import type { TranslateFn, TranslationKey } from '../../i18n'

export type RecommendedModelPreset = {
  id: string
  provider: ProviderName
  modelId: string
  displayName: string
  badgeKey: TranslationKey
  summaryKey: TranslationKey
}

export const RECOMMENDED_MODEL_PRESETS: readonly RecommendedModelPreset[] = [
  // Anthropic / Claude
  {
    id: 'anthropic-smartest',
    provider: 'anthropic',
    modelId: 'claude-sonnet-4-5',
    displayName: 'Claude Sonnet 4.5',
    badgeKey: 'settings.aiModels.recommendations.badges.smartest',
    summaryKey: 'settings.aiModels.recommendations.summaries.claudeSmartest',
  },
  {
    id: 'anthropic-fast',
    provider: 'anthropic',
    modelId: 'claude-3-7-sonnet',
    displayName: 'Claude 3.7 Sonnet',
    badgeKey: 'settings.aiModels.recommendations.badges.fast',
    summaryKey: 'settings.aiModels.recommendations.summaries.claudeFast',
  },
  // OpenAI Codex (Subscription)
  {
    id: 'codex-smartest',
    provider: 'openai-codex',
    modelId: 'gpt-6.1-sol',
    displayName: 'GPT-6.1-Sol',
    badgeKey: 'settings.aiModels.recommendations.badges.smartest',
    summaryKey: 'settings.aiModels.recommendations.summaries.codexSmartest',
  },
  {
    id: 'codex-fast',
    provider: 'openai-codex',
    modelId: 'gpt-6-luna',
    displayName: 'GPT-6-Luna',
    badgeKey: 'settings.aiModels.recommendations.badges.fast',
    summaryKey: 'settings.aiModels.recommendations.summaries.codexFast',
  },
  // Google Antigravity (Subscription)
  {
    id: 'antigravity-smartest',
    provider: 'google-antigravity',
    modelId: 'gemini-3.1-pro-high',
    displayName: 'Gemini 3.1 Pro High',
    badgeKey: 'settings.aiModels.recommendations.badges.smartest',
    summaryKey: 'settings.aiModels.recommendations.summaries.agySmartest',
  },
  {
    id: 'antigravity-fast',
    provider: 'google-antigravity',
    modelId: 'claude-sonnet-4-6',
    displayName: 'Claude Sonnet 4.6',
    badgeKey: 'settings.aiModels.recommendations.badges.fast',
    summaryKey: 'settings.aiModels.recommendations.summaries.agyFast',
  },
  // OpenRouter
  {
    id: 'openrouter-auto',
    provider: 'openrouter',
    modelId: 'openrouter/auto',
    displayName: 'OpenRouter Auto',
    badgeKey: 'settings.aiModels.recommendations.badges.auto',
    summaryKey: 'settings.aiModels.recommendations.summaries.openrouterAuto',
  },
  {
    id: 'openrouter-smartest',
    provider: 'openrouter',
    modelId: 'anthropic/claude-sonnet-4.5',
    displayName: 'Claude Sonnet 4.5',
    badgeKey: 'settings.aiModels.recommendations.badges.smartest',
    summaryKey: 'settings.aiModels.recommendations.summaries.openrouterSmartest',
  },
  // OpenAI
  {
    id: 'openai-smartest',
    provider: 'openai',
    modelId: 'gpt-5.4',
    displayName: 'GPT-5.4',
    badgeKey: 'settings.aiModels.recommendations.badges.smartest',
    summaryKey: 'settings.aiModels.recommendations.summaries.openaiSmartest',
  },
  {
    id: 'openai-fast',
    provider: 'openai',
    modelId: 'gpt-4.1',
    displayName: 'GPT-4.1',
    badgeKey: 'settings.aiModels.recommendations.badges.fast',
    summaryKey: 'settings.aiModels.recommendations.summaries.openaiFast',
  },
  // Ollama (Local free)
  {
    id: 'ollama-local',
    provider: 'ollama',
    modelId: 'llama3.2',
    displayName: 'Llama 3.2 (Local)',
    badgeKey: 'settings.aiModels.recommendations.badges.free',
    summaryKey: 'settings.aiModels.recommendations.summaries.ollamaLocal',
  },
  // NVIDIA NIM
  {
    id: 'nvidia-fast',
    provider: 'nvidia',
    modelId: 'meta/llama-3.3-70b-instruct',
    displayName: 'Llama 3.3 70B',
    badgeKey: 'settings.aiModels.recommendations.badges.fast',
    summaryKey: 'settings.aiModels.recommendations.summaries.nvidiaFast',
  },
] as const

export function getRecommendedModelsForProvider(provider: string): RecommendedModelPreset[] {
  return RECOMMENDED_MODEL_PRESETS.filter((preset) => preset.provider === provider)
}

export function getDefaultRecommendedModelId(provider: ProviderName): string | undefined {
  return RECOMMENDED_MODEL_PRESETS.find((preset) => preset.provider === provider)?.modelId
}

/**
 * Translates any API or network failure into a clear, human-friendly sentence without raw HTTP codes
 * or leaking secrets.
 */
export function humanizeProviderError(error: unknown, t: TranslateFn): string {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) {
      return t('settings.aiModels.errors.invalidKey')
    }
    if (error.status === 429 || error.category === 'RATE_LIMITED') {
      return t('settings.aiModels.errors.rateLimited')
    }
    if (error.status === 0) {
      return t('settings.aiModels.errors.unreachable')
    }
    if (error.status >= 500) {
      return t('settings.aiModels.errors.serverUnavailable')
    }
  }
  return t('settings.aiModels.errors.generic')
}

export function humanizeCliDiagnosis(
  code: CliSetupTestResult['diagnosis_code'],
  t: TranslateFn,
): string {
  switch (code) {
    case 'ready':
      return t('settings.aiModels.cliSetup.feedback.testReady')
    case 'not_installed':
      return t('settings.aiModels.cliSetup.feedback.testNotInstalled')
    case 'unsupported_version':
      return t('settings.aiModels.cliSetup.feedback.testUnsupported')
    case 'not_authenticated':
      return t('settings.aiModels.cliSetup.feedback.testNotAuthenticated')
    default:
      return t('settings.aiModels.cliSetup.feedback.testError')
  }
}
