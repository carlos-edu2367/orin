import type { AccountRole, PushMode, PushUrgencyPolicy } from '../storage/types';

export type PushUrgency = 'immediate' | 'normal' | 'digest';
export type WakeKind = 'wake' | 'dismiss';
export type ExperienceMode = 'auto' | 'standard' | 'developer';

export interface HealthResponse {
  readonly status: string;
  readonly version?: string;
}

export interface MobileCompatibilityResponse {
  readonly min_apk_version: string;
  readonly latest_apk_version: string;
  readonly apk_download_url: string | null;
  readonly sha256: string | null;
  readonly supported_push_modes: readonly PushMode[];
  readonly server_version: string;
  readonly server_id_hash: string;
}

export interface AuthUserPublic {
  readonly user_id: string;
  readonly username: string;
  readonly display_name: string;
  readonly role: AccountRole;
  readonly active: boolean;
  readonly must_change_password: boolean;
  readonly ui_locale?: string;
  readonly preferred_language?: string;
  readonly experience_mode?: ExperienceMode;
}

export type CapabilitiesMap = Readonly<Record<string, boolean>>;

export interface DeviceRecordPublic {
  readonly device_id: string;
  readonly user_id?: string;
  readonly device_name: string;
  readonly platform: 'android' | 'ios' | 'desktop' | 'cli' | string;
  readonly scopes?: readonly string[];
  readonly has_public_key?: boolean;
  readonly has_push_token?: boolean;
  readonly push_mode?: PushMode;
  readonly has_push_endpoint?: boolean;
  readonly push_endpoint_host?: string | null;
  readonly push_urgency_policy?: PushUrgencyPolicy;
  readonly push_locale?: string | null;
  readonly push_updated_at?: string | null;
  readonly last_ip?: string | null;
  readonly last_seen_at?: string;
  readonly revoked?: boolean;
  readonly created_at?: string;
  readonly access_expires_at?: string;
  readonly refresh_expires_at?: string;
}

export interface DeviceTokenPair {
  readonly device: DeviceRecordPublic;
  readonly access_token: string;
  readonly refresh_token: string;
  readonly token_type: string;
  readonly access_expires_at: string;
  readonly refresh_expires_at: string;
}

export interface AuthMeResponse {
  readonly user: AuthUserPublic;
  readonly csrf_token?: string | null;
  readonly capabilities?: Readonly<Record<string, unknown>>;
}

export interface PairWithCodeInput {
  readonly pairing_code: string;
  readonly device_name: string;
  readonly platform?: 'android';
  readonly scopes?: readonly string[];
  readonly push_token?: string | null;
}

export interface PairWithPasswordInput {
  readonly username: string;
  readonly password: string;
  readonly device_name: string;
  readonly platform?: 'android';
  readonly scopes?: readonly string[];
  readonly push_token?: string | null;
}

export interface InvitePreview {
  readonly invite_id?: string;
  readonly server_url?: string | null;
  readonly suggested_display_name: string | null;
  readonly role: AccountRole;
  readonly default_ui_locale: string;
  readonly default_preferred_language: string;
  readonly use_shared_ai_pool: boolean;
  readonly expires_at: string | null;
}

export interface AcceptInviteNativeInput {
  readonly username: string;
  readonly password: string;
  readonly display_name?: string | null;
  readonly ui_locale?: string | null;
  readonly preferred_language?: string | null;
  readonly experience_mode?: ExperienceMode;
  readonly device_name: string;
  readonly platform?: 'android';
  readonly push_token?: string | null;
}

export interface AcceptInviteNativeResponse extends DeviceTokenPair {
  readonly user: AuthUserPublic;
  readonly capabilities: Readonly<Record<string, unknown>>;
}

export interface UserPreferences {
  readonly display_name?: string | null;
  readonly ui_locale: string;
  readonly preferred_language: string;
  readonly experience_mode: ExperienceMode | null;
}

export interface PreferencesEnvelopeResponse {
  readonly preferences: UserPreferences;
  readonly user: AuthUserPublic | null;
}

export interface UpdatePreferencesInput {
  readonly ui_locale?: string;
  readonly preferred_language?: string;
  readonly experience_mode?: ExperienceMode;
}

export type PulseStatus = 'active' | 'paused' | 'sleeping' | 'quota_limited';
/** `plush` is rendered on desktop only; mobile falls back to an orb visual. */
export type PulseMascotFamily = 'orb' | 'mascot' | 'plush';

export interface PulseInstance {
  readonly pulse_id: string;
  readonly user_id: string;
  readonly slug: string;
  readonly is_primary: boolean;
  readonly display_name: string;
  readonly user_nickname: string | null;
  readonly response_language: string | null;
  readonly effective_response_language?: string;
  readonly template_id: string | null;
  readonly role_summary: string | null;
  readonly status: PulseStatus;
  readonly autonomy_level: number;
  readonly mascot_family: PulseMascotFamily;
  readonly mascot_preset: string;
  readonly mascot_config: Readonly<Record<string, unknown>>;
  readonly traits: Readonly<Record<string, number>>;
  readonly bond_stage: string;
  readonly affinity_score: number;
  readonly current_mood: string;
  readonly style_notes: readonly string[];
  readonly interaction_count: number;
  readonly scoped_project_ids: readonly string[];
  readonly primary_conversation_id: string | null;
  readonly pending_initiatives_count: number;
  readonly active_objectives_count: number;
  readonly suggested_objectives_count: number;
  readonly feed_instructions?: string | null;
  readonly effective_feed_instructions?: string | null;
  readonly feed_instructions_dismissed?: boolean;
  readonly created_at: string | null;
  readonly updated_at: string | null;
}

export interface CreatePulseInput {
  readonly display_name?: string;
  readonly slug?: string;
  readonly template_id?: string;
  readonly from_prompt?: string;
  readonly role_summary?: string;
  readonly response_language?: string;
  readonly user_nickname?: string;
  readonly autonomy_level?: number;
  readonly mascot_family?: PulseMascotFamily;
  readonly mascot_preset?: string;
  readonly mascot_config?: Readonly<Record<string, unknown>>;
  readonly traits?: Readonly<Record<string, number>>;
  readonly scoped_project_ids?: readonly string[];
}

export interface UpdatePulseInput {
  readonly display_name?: string;
  readonly user_nickname?: string | null;
  readonly response_language?: string | null;
  readonly role_summary?: string | null;
  readonly status?: PulseStatus;
  readonly autonomy_level?: number;
  readonly mascot_family?: PulseMascotFamily;
  readonly mascot_preset?: string;
  readonly mascot_config?: Readonly<Record<string, unknown>>;
  readonly traits?: Readonly<Record<string, number>>;
  readonly style_notes?: readonly string[];
  readonly scoped_project_ids?: readonly string[];
}

export interface EnsurePulseConversationResponse {
  readonly conversation_id: string;
  readonly pulse_id: string;
  readonly created?: boolean;
}

export interface ReflectNowResponse {
  readonly status: string;
  readonly pulse_id?: string;
  readonly initiatives_created?: number;
}

export type PulseInitiativeState =
  | 'evaluating'
  | 'running'
  | 'awaiting_approval'
  | 'ready'
  | 'approved'
  | 'rejected'
  | 'snoozed'
  | 'cancelled'
  | 'failed';

export interface PulseInitiative {
  readonly initiative_id: string;
  readonly pulse_id: string;
  readonly pulse_name?: string | null;
  readonly kind: string;
  readonly title: string;
  readonly summary_markdown: string;
  readonly urgency: PushUrgency;
  readonly state: PulseInitiativeState;
  readonly tainted: boolean;
  readonly orchestrated_conversation_id?: string | null;
  readonly metadata?: Readonly<Record<string, unknown>>;
  readonly created_at: string | null;
  readonly updated_at: string | null;
}

export interface PulseFeedResponse {
  readonly items: readonly PulseInitiative[];
  readonly next_cursor?: string | null;
}

export type PulseFeedTab = 'all' | 'feed' | 'ideas';

export interface FeedInstructionsRecord {
  readonly pulse_id: string;
  readonly feed_instructions: string | null;
  readonly effective_feed_instructions: string;
  readonly dismissed: boolean;
  readonly updated_at: string | null;
}

export type PulseFeedInstructions = FeedInstructionsRecord;

export interface UpdateFeedInstructionsInput {
  readonly feed_instructions?: string | null;
  readonly dismissed?: boolean;
}

export type ProactiveActionDecision = 'approve' | 'reject' | 'snooze';
export type ProactiveActionStyle = 'primary' | 'secondary';

export interface ProactiveActionOption {
  readonly id: string;
  readonly label: string;
  readonly decision?: ProactiveActionDecision;
  readonly action_type?: string;
  readonly style?: ProactiveActionStyle;
  readonly payload?: Readonly<Record<string, unknown>>;
}

export interface ProactiveActionGroup {
  readonly action_group_id: string;
  readonly initiative_id?: string | null;
  readonly objective_id?: string | null;
  readonly prompt?: string | null;
  readonly options: readonly ProactiveActionOption[];
  readonly resolved_option_id?: string | null;
  readonly resolved_at?: string | null;
  readonly resolved_via?: string | null;
  readonly resolved_by_message_id?: string | null;
  readonly execution_status?: 'approved' | 'queued' | 'running' | 'failed' | null;
}

export type ProactiveActionsBlock = ProactiveActionGroup;

export interface ResolveProactiveActionInput {
  readonly message_id: string;
  readonly group_id: string;
  readonly option_id: string;
  readonly resolved_via?: 'android' | 'mobile' | 'web' | 'desktop' | 'discord' | 'api';
}

export interface ResolveProactiveActionResponse {
  readonly resolution_id: string;
  readonly status?: string;
  readonly execution_status?: 'approved' | 'queued' | 'running' | 'failed' | null;
  readonly dispatched?: boolean;
  readonly idempotent_replay?: boolean;
  readonly messages?: readonly ConversationMessage[];
  readonly initiative?: PulseInitiative | null;
  readonly objective?: PulseObjective | null;
}

export interface LinkPreviewItem {
  readonly url: string;
  readonly domain: string;
  readonly title: string;
  readonly description?: string | null;
  readonly thumbnail_library_item_id?: string | null;
}

export type InitiativeDecision = 'approve' | 'reject' | 'snooze' | 'cancel' | 'feedback';

export interface InitiativeDecisionInput {
  readonly decision: InitiativeDecision;
  readonly resolved_via?: 'android' | 'mobile' | 'web' | 'desktop' | 'discord' | 'api';
  readonly snooze_minutes?: number;
  readonly snoozed_until?: string;
  readonly signal_kind?: string;
  readonly note?: string;
  readonly dispatch?: boolean;
}

export interface InitiativeDecisionResponse {
  readonly initiative: PulseInitiative;
  readonly orchestrated_conversation_id?: string | null;
}

export type PulseObjectiveCategory =
  | 'health'
  | 'relationships'
  | 'finance'
  | 'career'
  | 'interests'
  | 'productivity'
  | 'custom';

export type ObjectiveCheckStatus =
  | 'never'
  | 'success'
  | 'partial'
  | 'failed'
  | 'unsupported'
  | 'needs_execution';

export interface ObjectiveCheckEvidence {
  readonly source: string;
  readonly kind: string;
  readonly checked_at: string;
  readonly items_scanned?: number;
  readonly highlights?: readonly string[];
}

export interface PulseObjectiveTrackingConfig {
  readonly sources?: readonly string[];
  readonly criteria?: readonly string[];
  readonly notes?: string | null;
  readonly auto_check_approved?: boolean;
  readonly [key: string]: unknown;
}

export interface PulseObjective {
  readonly objective_id: string;
  readonly user_id: string;
  readonly pulse_id: string;
  readonly project_id: string | null;
  readonly title: string;
  readonly description: string;
  readonly source_kind: string;
  readonly status: string;
  readonly priority: string;
  readonly horizon: string;
  readonly autonomy_override: number | null;
  readonly freshness_score: number;
  readonly target_date: string | null;
  readonly category?: PulseObjectiveCategory | null;
  readonly cadence_minutes?: number | null;
  readonly last_checked_at?: string | null;
  readonly next_check_at?: string | null;
  readonly last_check_summary?: string | null;
  readonly last_check_status?: ObjectiveCheckStatus | null;
  readonly last_check_evidence?: readonly ObjectiveCheckEvidence[];
  readonly tracking_config?: PulseObjectiveTrackingConfig | null;
  readonly created_at: string | null;
  readonly updated_at: string | null;
}

export interface CreateObjectiveInput {
  readonly pulse_id?: string;
  readonly title: string;
  readonly description?: string;
  readonly project_id?: string | null;
  readonly priority?: 'low' | 'normal' | 'high';
  readonly horizon?: 'short_term' | 'mid_term' | 'long_term';
  readonly autonomy_override?: number | null;
  readonly target_date?: string | null;
  readonly category?: PulseObjectiveCategory;
  readonly cadence_minutes?: number | null;
  readonly tracking_config?: PulseObjectiveTrackingConfig | null;
}

export interface UpdateObjectiveInput {
  readonly title?: string;
  readonly description?: string;
  readonly project_id?: string | null;
  readonly status?: string;
  readonly priority?: string;
  readonly horizon?: string;
  readonly autonomy_override?: number | null;
  readonly target_date?: string | null;
  readonly confirm?: boolean;
  readonly category?: PulseObjectiveCategory;
  readonly cadence_minutes?: number | null;
  readonly tracking_config?: PulseObjectiveTrackingConfig | null;
  readonly last_check_summary?: string | null;
}

export interface ObjectiveCheckNowResponse {
  readonly objective: PulseObjective;
  readonly status: ObjectiveCheckStatus;
  readonly summary: string;
  readonly evidence?: readonly ObjectiveCheckEvidence[];
  readonly has_material_update?: boolean;
  readonly unverified_external_sources?: readonly string[];
  readonly initiative_id?: string | null;
}

export type PulseLibraryTab = 'files' | 'media';
export type PulseLibraryItemKind = 'document' | 'image' | 'audio' | 'video' | 'space' | 'other';

export interface PulseLibraryItem {
  readonly item_id: string;
  readonly kind: PulseLibraryItemKind;
  readonly name: string;
  readonly subtitle?: string | null;
  readonly media_type?: string | null;
  readonly extension?: string | null;
  readonly bytes?: number | null;
  readonly conversation_id?: string | null;
  readonly message_id?: string | null;
  readonly project_id?: string | null;
  readonly previewable?: boolean;
  readonly downloadable?: boolean;
  readonly created_at?: string | null;
  readonly updated_at?: string | null;
}

export interface PulseLibraryResponse {
  readonly items: readonly PulseLibraryItem[];
  readonly next_cursor?: string | null;
  readonly total?: number;
}

export interface PulseLibraryTextPreview {
  readonly item_id: string;
  readonly filename: string;
  readonly name?: string;
  readonly media_type: string;
  readonly content: string;
  readonly truncated: boolean;
  readonly bytes: number;
}

export type PulseLibraryPreviewResponse = PulseLibraryTextPreview;

export interface ConversationActivityRecord {
  readonly event_id?: string;
  readonly event_type?: string;
  readonly summary?: string | null;
  readonly turn_id?: string | null;
  readonly payload?: Readonly<Record<string, unknown>>;
  readonly occurred_at?: string | null;
}

export interface ConversationMessageAttachment {
  readonly path?: string;
  readonly original_name?: string;
  readonly media_type?: string;
  readonly kind?: string;
  readonly bytes?: number;
}

export interface ConversationMessage {
  readonly message_id?: string;
  readonly id?: string;
  readonly turn_id?: string | null;
  readonly role: 'user' | 'assistant' | 'system';
  readonly content: string;
  readonly status?: string | null;
  readonly created_at?: string | null;
  readonly internal?: boolean;
  readonly attachments?: readonly ConversationMessageAttachment[];
  readonly metadata?: Readonly<Record<string, unknown>>;
}

export interface ConversationTurn {
  readonly turn_id: string;
  readonly state?: string;
  readonly status?: string;
  readonly created_at: string;
  readonly completed_at?: string | null;
}

export interface ConversationRecord {
  readonly conversation_id: string;
  readonly title?: string | null;
  readonly mode?: string;
  readonly activity_cursor?: string | null;
  readonly messages: readonly ConversationMessage[];
  readonly turns?: readonly ConversationTurn[];
  readonly activities?: readonly ConversationActivityRecord[];
}

export interface UploadedFileRecord {
  readonly upload_id: string;
  readonly filename: string;
  readonly media_type: string;
  readonly kind: string;
  readonly bytes: number;
}

export interface SendPulseMessageInput {
  readonly message: string;
  readonly live_mode?: boolean;
  readonly idempotency_key?: string;
  readonly attachments?: readonly string[];
}

export interface SendPulseMessageResponse {
  readonly conversation_id: string;
  readonly turn_id?: string;
  readonly status?: string;
}

export type StreamTicketPurpose = 'sse.mobile' | 'ws.live_voice';

export interface StreamTicketResponse {
  readonly ticket: string;
  readonly purpose: StreamTicketPurpose;
  readonly expires_at: string;
}

export interface RegisterPushInput {
  readonly device_id?: string;
  readonly push_mode: PushMode;
  readonly push_token?: string | null;
  readonly push_endpoint_url?: string | null;
  readonly push_urgency_policy?: PushUrgencyPolicy;
  readonly push_locale?: string;
}

export interface RegisterPushResponse {
  readonly device: DeviceRecordPublic;
  readonly server_id_hash: string;
}

export interface TestPushResponse {
  readonly result: {
    readonly device_id: string;
    readonly mode: PushMode;
    readonly status: string;
    readonly event_id: string;
    readonly http_status: number | null;
    readonly error: string | null;
  };
}

export interface MobileNotificationDetail {
  readonly event_id: string;
  readonly delivery_id: string;
  readonly pulse_id: string;
  readonly pulse_name: string | null;
  readonly initiative_id: string | null;
  readonly title: string;
  readonly summary: string;
  readonly urgency: PushUrgency;
  readonly tainted: boolean;
  readonly actions: readonly string[];
  readonly status: string;
  readonly resolved_via: string | null;
  readonly created_at: string;
}

export interface WakePayload {
  readonly protocol_version: number;
  readonly server_id_hash: string;
  readonly event_id: string;
  readonly urgency: PushUrgency;
  readonly kind: WakeKind;
  readonly sent_at: string;
}

export interface PresenceHeartbeatInput {
  readonly client_id: string;
  readonly surface?: 'mobile';
  readonly window_focused?: boolean;
  readonly active_conversation_id?: string | null;
}

export interface PresenceHeartbeatResponse {
  readonly presence: Readonly<Record<string, unknown>>;
}

export interface DiscordIntegrationState {
  readonly enabled: boolean;
  readonly configured: boolean;
  readonly bot_username?: string | null;
  readonly bot_application_id?: string | null;
  readonly status?: string;
  readonly message_content_intent?: string;
  readonly allowed_discord_user_ids?: readonly string[];
  readonly allowed_channel_ids?: readonly string[];
  readonly default_notify_channel_id?: string | null;
}

export interface UpdateDiscordConfigInput {
  readonly enabled: boolean;
  readonly bot_token?: string | null;
  readonly allowed_discord_user_ids?: readonly string[];
  readonly allowed_channel_ids?: readonly string[];
  readonly default_notify_channel_id?: string | null;
}

export interface TestDiscordInput {
  readonly bot_token?: string | null;
  readonly discord_user_id?: string | null;
  readonly send_dm?: boolean;
}

export interface DiscordGuild {
  readonly id: string;
  readonly name: string;
  readonly icon?: string | null;
}

export interface DiscordChannel {
  readonly id: string;
  readonly name: string;
  readonly type: number;
}

export interface DiscordPulseRoute {
  readonly pulse_id: string;
  readonly delivery_mode: 'dm' | 'channel' | 'thread';
  readonly guild_id: string | null;
  readonly channel_id: string | null;
  readonly thread_id: string | null;
  readonly voice_reply_enabled: boolean;
  readonly enabled: boolean;
}

export interface UpsertDiscordPulseRouteInput {
  readonly delivery_mode: 'dm' | 'channel' | 'thread';
  readonly guild_id?: string | null;
  readonly channel_id?: string | null;
  readonly thread_id?: string | null;
  readonly dedicated_bot_token?: string | null;
  readonly clear_dedicated_bot_token?: boolean;
  readonly voice_reply_enabled?: boolean;
  readonly enabled?: boolean;
}

export class OrinApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly category: string;
  readonly retryable: boolean;

  constructor(
    message: string,
    options: {
      status: number;
      code?: string;
      category?: string;
      retryable?: boolean;
    },
  ) {
    super(message);
    this.name = 'OrinApiError';
    this.status = options.status;
    this.code = options.code ?? 'api_error';
    this.category = options.category ?? 'UNKNOWN';
    this.retryable = options.retryable ?? false;
  }
}
