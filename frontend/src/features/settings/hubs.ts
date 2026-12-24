import type { TranslateFn, TranslationKey } from '../../i18n'
import type { BadgeMap, BadgeState } from './SettingsNav'
import type { SettingsAudience, SettingsBadge } from './sections'

export type SettingsHubId =
  | 'general'
  | 'pulse-voice'
  | 'ai-models'
  | 'channels-mobile'
  | 'capabilities'
  | 'privacy-server'

export type LegacyPreferencesTab = 'appearance' | 'general' | 'system' | 'about'

export type SettingsRequirement = 'admin' | 'host_folders' | 'server_session'

export type SettingsHubDefinition = {
  id: SettingsHubId
  path: string
  titleKey: TranslationKey
  shortTitleKey: TranslationKey
  descriptionKey: TranslationKey
  keywordsKey: TranslationKey
  badgeKeys: readonly SettingsBadge[]
  requires?: SettingsRequirement
}

export type SettingsSearchEntry = {
  id: string
  hubId: SettingsHubId
  anchor: string
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  keywords: readonly string[]
  requires?: SettingsRequirement
  accordionId?: string
}

export const SETTINGS_HUBS: readonly SettingsHubDefinition[] = [
  {
    id: 'general',
    path: '/settings/general',
    titleKey: 'settings.hubs.general.title',
    shortTitleKey: 'settings.hubs.general.shortTitle',
    descriptionKey: 'settings.hubs.general.description',
    keywordsKey: 'settings.hubs.general.keywords',
    badgeKeys: ['version'],
  },
  {
    id: 'pulse-voice',
    path: '/settings/pulse-voice',
    titleKey: 'settings.hubs.pulseVoice.title',
    shortTitleKey: 'settings.hubs.pulseVoice.shortTitle',
    descriptionKey: 'settings.hubs.pulseVoice.description',
    keywordsKey: 'settings.hubs.pulseVoice.keywords',
    badgeKeys: ['memory'],
  },
  {
    id: 'ai-models',
    path: '/settings/ai-models',
    titleKey: 'settings.hubs.aiModels.title',
    shortTitleKey: 'settings.hubs.aiModels.shortTitle',
    descriptionKey: 'settings.hubs.aiModels.description',
    keywordsKey: 'settings.hubs.aiModels.keywords',
    badgeKeys: ['providers'],
  },
  {
    id: 'channels-mobile',
    path: '/settings/channels-mobile',
    titleKey: 'settings.hubs.channelsMobile.title',
    shortTitleKey: 'settings.hubs.channelsMobile.shortTitle',
    descriptionKey: 'settings.hubs.channelsMobile.description',
    keywordsKey: 'settings.hubs.channelsMobile.keywords',
    badgeKeys: [],
  },
  {
    id: 'capabilities',
    path: '/settings/capabilities',
    titleKey: 'settings.hubs.capabilities.title',
    shortTitleKey: 'settings.hubs.capabilities.shortTitle',
    descriptionKey: 'settings.hubs.capabilities.description',
    keywordsKey: 'settings.hubs.capabilities.keywords',
    badgeKeys: ['skills', 'mcp', 'plugins', 'schedules'],
  },
  {
    id: 'privacy-server',
    path: '/settings/privacy-server',
    titleKey: 'settings.hubs.privacyServer.title',
    shortTitleKey: 'settings.hubs.privacyServer.shortTitle',
    descriptionKey: 'settings.hubs.privacyServer.description',
    keywordsKey: 'settings.hubs.privacyServer.keywords',
    badgeKeys: [],
  },
] as const

export const SETTINGS_SEARCH_ENTRIES: readonly SettingsSearchEntry[] = [
  // Hub 1: General & Appearance
  {
    id: 'general-appearance',
    hubId: 'general',
    anchor: 'appearance',
    titleKey: 'settings.general.appearanceTitle',
    descriptionKey: 'settings.general.appearanceDescription',
    keywords: [
      'theme',
      'tema',
      'appearance',
      'aparencia',
      'dark',
      'escuro',
      'light',
      'claro',
      'carbon',
      'midnight',
      'forest',
      'warm frosted',
      'accent',
      'cor',
      'glass',
      'liquid glass',
      'vidro',
      'blur',
      'ambient',
      'glow',
      'motion',
      'movimento',
      'reduce motion',
    ],
  },
  {
    id: 'general-language',
    hubId: 'general',
    anchor: 'language',
    titleKey: 'settings.general.languageTitle',
    descriptionKey: 'settings.general.languageDescription',
    keywords: [
      'language',
      'idioma',
      'lingua',
      'locale',
      'english',
      'ingles',
      'portuguese',
      'portugues',
      'pt-br',
      'response language',
      'reply language',
      'idioma de resposta',
      'auto',
      'spanish',
      'japanese',
      'french',
    ],
  },
  {
    id: 'general-experience',
    hubId: 'general',
    anchor: 'experience',
    titleKey: 'settings.general.experienceTitle',
    descriptionKey: 'settings.general.experienceDescription',
    keywords: [
      'experience',
      'experience mode',
      'modo',
      'standard',
      'padrao',
      'developer',
      'desenvolvedor',
      'auto',
      'adaptive',
      'orin code',
      'workbench',
      'complexity',
    ],
  },
  {
    id: 'general-runtime',
    hubId: 'general',
    anchor: 'runtime',
    titleKey: 'settings.capabilities.runtimeSettings',
    descriptionKey: 'settings.capabilities.developerToolsDescription',
    keywords: [
      'runtime',
      'code mode',
      'autonomy',
      'iterations',
      'limits',
      'execucao',
      'limites',
    ],
    accordionId: 'runtime',
  },
  {
    id: 'general-background',
    hubId: 'general',
    anchor: 'background',
    titleKey: 'settings.privacyServer.installationTitle',
    descriptionKey: 'settings.privacyServer.installationDescription',
    keywords: [
      'background',
      'segundo plano',
      'startup',
      'tray',
      'iniciar com o computador',
      'system tray',
      'baixa prioridade',
      'low priority',
      'desempenho',
      'performance',
      'cpu',
    ],
  },
  {
    id: 'general-about',
    hubId: 'general',
    anchor: 'about',
    titleKey: 'settings.privacyServer.installationTitle',
    descriptionKey: 'settings.privacyServer.installationDescription',
    keywords: [
      'about',
      'sobre',
      'version',
      'versao',
      'updates',
      'atualizacoes',
      'diagnostics',
      'diagnostico',
      'installation',
      'instalacao',
    ],
  },

  // Hub 2: Pulse & Voice
  {
    id: 'pulse-identity',
    hubId: 'pulse-voice',
    anchor: 'pulse-identity',
    titleKey: 'settings.pulseVoice.identityTitle',
    descriptionKey: 'settings.pulseVoice.identityDescription',
    keywords: [
      'pulse',
      'friend',
      'orin friend',
      'avatar',
      'orb',
      'mascot',
      'mascote',
      'aura',
      'prism',
      'solar',
      'nebula',
      'monolith',
      'orin glass',
      'personality',
      'personalidade',
      'tone',
      'tom',
      'soul',
      'soul.md',
    ],
  },
  {
    id: 'pulse-rhythm',
    hubId: 'pulse-voice',
    anchor: 'pulse-rhythm',
    titleKey: 'settings.pulseVoice.autonomyTitle',
    descriptionKey: 'settings.pulseVoice.autonomyDescription',
    keywords: [
      'proactivity',
      'proatividade',
      'autonomy',
      'autonomia',
      'pace',
      'ritmo',
      'light',
      'balanced',
      'intensive',
      'quiet hours',
      'silencio',
      'horario silencioso',
      'budget',
    ],
  },
  {
    id: 'pulse-voice-audio',
    hubId: 'pulse-voice',
    anchor: 'voice',
    titleKey: 'settings.pulseVoice.voiceTitle',
    descriptionKey: 'settings.pulseVoice.voiceDescription',
    keywords: [
      'voice',
      'voz',
      'microphone',
      'microfone',
      'mic',
      'audio',
      'speaker',
      'alto-falante',
      'tts',
      'stt',
      'wake word',
      'palavra de ativacao',
      'live voice',
    ],
  },
  {
    id: 'pulse-memory',
    hubId: 'pulse-voice',
    anchor: 'memory',
    titleKey: 'settings.privacyServer.memoryTitle',
    descriptionKey: 'settings.privacyServer.memoryDescription',
    keywords: [
      'memory',
      'memoria',
      'memories',
      'memorias',
      'remember',
      'lembrar',
      'facts',
      'fatos',
    ],
  },
  {
    id: 'pulse-characters',
    hubId: 'pulse-voice',
    anchor: 'characters',
    titleKey: 'settings.pulseVoice.avatarStyleLabel',
    descriptionKey: 'settings.pulseVoice.identityDescription',
    keywords: [
      'characters',
      'personagens',
      'sprites',
      'pixel',
      'scene',
      'cena',
      'subagents',
    ],
  },

  // Hub 3: AI & Models
  {
    id: 'ai-orin-auto',
    hubId: 'ai-models',
    anchor: 'orin-auto',
    titleKey: 'settings.aiModels.routingTitle',
    descriptionKey: 'settings.aiModels.routingDescription',
    keywords: [
      'auto',
      'orin auto',
      'smart',
      'automatico',
      'inteligente',
      'routing',
      'roteamento',
      'shared pool',
      'pool compartilhado',
      'default model',
    ],
  },
  {
    id: 'ai-providers',
    hubId: 'ai-models',
    anchor: 'providers',
    titleKey: 'settings.aiModels.providersTitle',
    descriptionKey: 'settings.aiModels.providersDescription',
    keywords: [
      'providers',
      'provedores',
      'api key',
      'chave api',
      'chave de api',
      'key',
      'openrouter',
      'openai',
      'anthropic',
      'claude',
      'gpt',
      'gemini',
      'nvidia',
      'ollama',
      'omniroute',
      'opencode',
      'models',
      'modelos',
    ],
  },
  {
    id: 'ai-quota',
    hubId: 'ai-models',
    anchor: 'quota',
    titleKey: 'settings.aiModels.advancedAiTitle',
    descriptionKey: 'settings.aiModels.advancedAiDescription',
    keywords: [
      'quota',
      'cota',
      'effort',
      'esforco',
      'reasoning',
      'raciocinio',
      'context window',
      'limits',
      'limites',
    ],
  },
  {
    id: 'ai-web-search',
    hubId: 'ai-models',
    anchor: 'web-search',
    titleKey: 'settings.aiModels.webSearchTitle',
    descriptionKey: 'settings.aiModels.webSearchDescription',
    keywords: [
      'web search',
      'pesquisa web',
      'search',
      'busca',
      'brave',
      'internet',
      'online',
    ],
  },
  {
    id: 'ai-advanced-models',
    hubId: 'ai-models',
    anchor: 'advanced-models',
    titleKey: 'settings.aiModels.visionModelLabel',
    descriptionKey: 'settings.aiModels.mediaModelsLabel',
    keywords: [
      'vision',
      'visao',
      'leitura visual',
      'image',
      'imagem',
      'media',
      'midia',
      'audio generation',
      'video',
      'advanced models',
      'modelos avancados',
    ],
    accordionId: 'advanced-models',
  },

  // Hub 4: Channels & Mobile
  {
    id: 'channels-mobile-devices',
    hubId: 'channels-mobile',
    anchor: 'mobile-devices',
    titleKey: 'settings.channelsMobile.mobileTitle',
    descriptionKey: 'settings.channelsMobile.mobileDescription',
    keywords: [
      'mobile',
      'celular',
      'phone',
      'telefone',
      'qr',
      'qr code',
      'pair',
      'parear',
      'apk',
      'android',
      'ios',
      'devices',
      'dispositivos',
      'pat',
      'api key',
      'personal access token',
      'vps',
    ],
  },
  {
    id: 'channels-discord',
    hubId: 'channels-mobile',
    anchor: 'discord',
    titleKey: 'settings.channelsMobile.discordTitle',
    descriptionKey: 'settings.channelsMobile.discordDescription',
    keywords: [
      'discord',
      'bot',
      'bot token',
      'dm',
      'channel',
      'canal',
      'snowflake',
      'guild',
      'orin friend',
      'notifications',
      'notificacoes',
    ],
  },

  // Hub 5: Capabilities & Extensions
  {
    id: 'capabilities-skills',
    hubId: 'capabilities',
    anchor: 'skills',
    titleKey: 'settings.capabilities.skillsTitle',
    descriptionKey: 'settings.capabilities.skillsDescription',
    keywords: ['skills', 'habilidades', 'playbooks', 'capabilities', 'capacidades'],
  },
  {
    id: 'capabilities-connections',
    hubId: 'capabilities',
    anchor: 'connections',
    titleKey: 'settings.capabilities.toolsMcpTitle',
    descriptionKey: 'settings.capabilities.toolsMcpDescription',
    keywords: [
      'mcp',
      'connections',
      'conexoes',
      'servers',
      'servidores',
      'tools',
      'ferramentas',
      'stdio',
    ],
  },
  {
    id: 'capabilities-routines',
    hubId: 'capabilities',
    anchor: 'routines',
    titleKey: 'settings.capabilities.automationsTitle',
    descriptionKey: 'settings.capabilities.automationsDescription',
    keywords: [
      'schedules',
      'agendamentos',
      'routines',
      'rotinas',
      'cron',
      'automations',
      'automacoes',
      'recurring',
    ],
  },
  {
    id: 'capabilities-plugins',
    hubId: 'capabilities',
    anchor: 'plugins',
    titleKey: 'settings.capabilities.managePlugins',
    descriptionKey: 'settings.capabilities.toolsMcpDescription',
    keywords: ['plugins', 'extensions', 'extensoes', 'packages', 'pacotes'],
  },
  {
    id: 'capabilities-developer-extensions',
    hubId: 'capabilities',
    anchor: 'developer-extensions',
    titleKey: 'settings.capabilities.developerToolsTitle',
    descriptionKey: 'settings.capabilities.developerToolsDescription',
    keywords: [
      'developer extensions',
      'orchestration',
      'orquestracao',
      'agents',
      'agentes',
      'subagents',
      'hooks',
      'mcp scopes',
      'mcp por escopo',
      'output styles',
      'estilo de resposta',
      'keybindings',
      'atalhos',
      'shortcuts',
      'teclado',
    ],
    accordionId: 'developer-extensions',
  },

  // Hub 6: Privacy & Server
  {
    id: 'privacy-permissions',
    hubId: 'privacy-server',
    anchor: 'permissions',
    titleKey: 'settings.privacyServer.securityTitle',
    descriptionKey: 'settings.privacyServer.securityDescription',
    keywords: [
      'permissions',
      'permissoes',
      'security',
      'seguranca',
      'sandbox',
      'approval',
      'aprovacao',
      'rules',
      'regras',
    ],
    requires: 'host_folders',
  },
  {
    id: 'privacy-files-folders',
    hubId: 'privacy-server',
    anchor: 'files-folders',
    titleKey: 'settings.capabilities.workspacesTitle',
    descriptionKey: 'settings.capabilities.sandboxStatus',
    keywords: [
      'workspace',
      'workspaces',
      'files',
      'arquivos',
      'folders',
      'pastas',
      'trusted folders',
      'pastas confiaveis',
      'sandbox',
    ],
  },
  {
    id: 'privacy-browser',
    hubId: 'privacy-server',
    anchor: 'browser',
    titleKey: 'settings.capabilities.sandboxStatus',
    descriptionKey: 'settings.capabilities.developerToolsDescription',
    keywords: ['browser', 'navegador', 'chromium', 'playwright', 'web'],
  },
  {
    id: 'privacy-people-pool',
    hubId: 'privacy-server',
    anchor: 'people-pool',
    titleKey: 'settings.privacyServer.serverAdminTitle',
    descriptionKey: 'settings.privacyServer.serverAdminDescription',
    keywords: [
      'users',
      'usuarios',
      'perfis',
      'profiles',
      'people',
      'pessoas',
      'admin',
      'invites',
      'convites',
      'magic invite',
      'shared pool',
      'pool compartilhado',
      'team',
      'equipe',
    ],
    requires: 'admin',
  },
] as const

const ANCHOR_ALIASES: Record<string, string> = {
  'quota-effort': 'quota',
  vision: 'advanced-models',
  media: 'advanced-models',
  omniroute: 'providers',
  mcp: 'connections',
  schedules: 'routines',
  orchestration: 'developer-extensions',
  agents: 'developer-extensions',
  hooks: 'developer-extensions',
  'mcp-scopes': 'developer-extensions',
  'output-styles': 'developer-extensions',
  keybindings: 'developer-extensions',
  security: 'permissions',
  workspace: 'files-folders',
  'trusted-folders': 'files-folders',
  users: 'people-pool',
  'devices-access': 'mobile-devices',
  soul: 'pulse-identity',
}

const ACCORDION_FOR_ANCHOR: Record<string, string> = {
  'advanced-models': 'advanced-models',
  vision: 'advanced-models',
  media: 'advanced-models',
  'developer-extensions': 'developer-extensions',
  orchestration: 'developer-extensions',
  agents: 'developer-extensions',
  hooks: 'developer-extensions',
  'mcp-scopes': 'developer-extensions',
  'output-styles': 'developer-extensions',
  keybindings: 'developer-extensions',
  soul: 'pulse-soul',
  runtime: 'runtime',
}

export function meetsRequirement(
  requires: SettingsRequirement | undefined,
  audience: SettingsAudience,
): boolean {
  if (!requires) return true
  if (requires === 'admin') return Boolean(audience.isAdmin && audience.capabilities.user_admin)
  if (requires === 'server_session') return Boolean(audience.capabilities.user_admin)
  if (requires === 'host_folders') return Boolean(audience.capabilities.host_folders)
  return true
}

export function visibleSettingsHubs(audience: SettingsAudience): SettingsHubDefinition[] {
  return SETTINGS_HUBS.filter((hub) => meetsRequirement(hub.requires, audience))
}

export function isSettingsHubId(value: string): value is SettingsHubId {
  return SETTINGS_HUBS.some((hub) => hub.id === value)
}

export function findSettingsHub(pathname: string): SettingsHubDefinition | undefined {
  return SETTINGS_HUBS.find(
    (hub) => pathname === hub.path || pathname.startsWith(`${hub.path}/`),
  )
}

export function mapLegacyTabToHub(tab?: LegacyPreferencesTab): SettingsHubId {
  if (tab === 'system') return 'privacy-server'
  return 'general'
}

export function normalizeAnchorId(rawAnchor: string): string {
  const cleaned = rawAnchor.replace(/^#/, '').replace(/^section-/, '').trim().toLowerCase()
  return ANCHOR_ALIASES[cleaned] ?? cleaned
}

export function resolveAccordionForAnchor(rawAnchor: string): string | null {
  const cleaned = rawAnchor.replace(/^#/, '').replace(/^section-/, '').trim().toLowerCase()
  return ACCORDION_FOR_ANCHOR[cleaned] ?? null
}

function normalizeSearchToken(value: string): string {
  return value
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim()
}

export function searchSettingsEntries(
  query: string,
  audience: SettingsAudience,
  translateFn: TranslateFn,
): SettingsSearchEntry[] {
  const normalizedQuery = normalizeSearchToken(query)
  if (!normalizedQuery) return []

  const tokens = normalizedQuery.split(/\s+/).filter(Boolean)
  const visibleHubIds = new Set(visibleSettingsHubs(audience).map((hub) => hub.id))

  const scored: Array<{ entry: SettingsSearchEntry; score: number }> = []

  for (const entry of SETTINGS_SEARCH_ENTRIES) {
    if (!visibleHubIds.has(entry.hubId)) continue
    if (!meetsRequirement(entry.requires, audience)) continue

    const hub = SETTINGS_HUBS.find((candidate) => candidate.id === entry.hubId)
    const title = normalizeSearchToken(translateFn(entry.titleKey))
    const description = normalizeSearchToken(translateFn(entry.descriptionKey))
    const hubTitle = hub ? normalizeSearchToken(translateFn(hub.titleKey)) : ''
    const hubKeywords = hub ? normalizeSearchToken(translateFn(hub.keywordsKey)) : ''
    const entryKeywords = entry.keywords.map(normalizeSearchToken).join(' ')
    const haystack = `${title} ${description} ${hubTitle} ${hubKeywords} ${entryKeywords} ${entry.anchor}`

    const allMatch = tokens.every((token) => haystack.includes(token))
    if (!allMatch) continue

    let score = 1
    if (title.includes(normalizedQuery)) score += 6
    else if (tokens.every((token) => title.includes(token))) score += 4
    if (entryKeywords.includes(normalizedQuery)) score += 3
    if (description.includes(normalizedQuery)) score += 2
    if (hubTitle.includes(normalizedQuery)) score += 1

    scored.push({ entry, score })
  }

  return scored
    .sort((left, right) => right.score - left.score)
    .map((item) => item.entry)
}

export function aggregateHubBadge(
  hub: SettingsHubDefinition,
  badges: BadgeMap,
): BadgeState | undefined {
  let pending = false
  let numericTotal = 0
  let hasNumeric = false
  let fallbackValue: string | null = null

  for (const key of hub.badgeKeys) {
    const badge = badges[key]
    if (!badge) continue
    if (badge.pending) pending = true
    const parsed = Number(badge.value)
    if (Number.isFinite(parsed) && /^\d+$/.test(badge.value.trim())) {
      numericTotal += parsed
      hasNumeric = true
    } else if (fallbackValue === null && badge.value.trim()) {
      fallbackValue = badge.value.trim()
    }
  }

  if (hasNumeric) {
    return { value: String(numericTotal), pending }
  }
  if (fallbackValue !== null) {
    return { value: fallbackValue, pending }
  }
  return undefined
}
