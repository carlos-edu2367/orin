import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BackHandler,
  FlatList,
  Keyboard,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import Animated, {
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import { SseFrameParser, type SseFrame } from '../api/mobileStreamClient';
import type {
  ConversationMessage,
  ConversationTurn,
  LinkPreviewItem,
  ProactiveActionGroup,
  PulseInstance,
  ResolveProactiveActionResponse,
} from '../api/types';
import { DOCK_HEIGHT } from '../components/FloatingBottomDock';
import { LinkedContextCard, type LinkedContextItem } from '../components/LinkedContextCard';
import { LinkPreviewCard } from '../components/LinkPreviewCard';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { MarkdownText } from '../components/MarkdownText';
import { ProactiveActionBlock } from '../components/ProactiveActionBlock';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { PulseIcon } from '../components/PulseIcon';
import { HEADER_CONTENT_HEIGHT } from '../components/UnifiedPulseHeader';
import { resolvePulseAvatarVisual } from '../components/pulseAvatarPaths';
import { useI18n, type SupportedLocale } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import {
  pickAttachmentFromSource,
  type AttachmentSource,
  type PendingAttachment,
} from '../utils/attachments';
import { isInternalSystemMessage } from '../utils/internalMessages';
import { parseUtcAwareDate } from '../utils/url';

const LONG_MESSAGE_THRESHOLD = 420;

export interface PulseChatScreenProps {
  readonly activePulse: PulseInstance;
  readonly conversationId: string | null;
  readonly activityCursor?: string | null;
  readonly messages: readonly ConversationMessage[];
  readonly turns?: readonly ConversationTurn[];
  readonly client: OrinMobileClient | null;
  readonly pulses?: readonly PulseInstance[];
  readonly isTyping?: boolean;
  readonly initialDraft?: string;
  readonly initialAttachment?: PendingAttachment | null;
  readonly onInitialAttachmentConsumed?: () => void;
  readonly hideHeader?: boolean;
  readonly dockVisible?: boolean;
  readonly accountScope?: string;
  readonly offline?: boolean;
  readonly onMessageSent?: (text: string, conversationId: string) => void | Promise<void>;
  readonly onTurnCompleted?: (conversationId: string) => void;
  readonly onProactiveActionResolved?: (response: ResolveProactiveActionResponse) => void;
  readonly onReloadConversation?: () => void;
  readonly onOpenVoice: () => void;
  readonly onOpenHub?: () => void;
  readonly onSelectPulse?: (pulseId: string) => void;
  readonly onOpenLinkedContext?: (item: LinkedContextItem) => void;
  readonly onAttach?: (source: 'camera' | 'gallery' | 'document') => void;
}

function formatTime12Hour(date: Date, locale: SupportedLocale): string {
  const hours = date.getHours();
  const minutes = String(date.getMinutes()).padStart(2, '0');
  if (locale === 'pt-BR') {
    return `${String(hours).padStart(2, '0')}:${minutes}`;
  }
  const suffix = hours >= 12 ? 'PM' : 'AM';
  const hour12 = hours % 12 === 0 ? 12 : hours % 12;
  return `${hour12}:${minutes} ${suffix}`;
}

export function formatChatTimestampDivider(
  iso: string | null | undefined,
  locale: SupportedLocale,
  t: (key: string) => string,
  now: Date = new Date(),
): string | null {
  const parsed = parseUtcAwareDate(iso);
  if (!parsed) return null;

  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfMsgDay = new Date(
    parsed.getFullYear(),
    parsed.getMonth(),
    parsed.getDate(),
  ).getTime();
  const dayDiff = Math.round((startOfToday - startOfMsgDay) / 86_400_000);
  const timePart = formatTime12Hour(parsed, locale);

  if (dayDiff === 0) {
    return `${t('chat.today')} ${timePart}`;
  }
  if (dayDiff === 1) {
    return `${t('chat.yesterday')} ${timePart}`;
  }
  const month = parsed.getMonth() + 1;
  const day = parsed.getDate();
  return locale === 'pt-BR' ? `${day}/${month} ${timePart}` : `${month}/${day} ${timePart}`;
}

function extractLinkedContext(message: ConversationMessage): LinkedContextItem | null {
  const meta = message.metadata;
  if (!meta) return null;
  const rawLinked = (meta.linked_context ?? meta.linked_session) as
    | Record<string, unknown>
    | undefined;
  if (rawLinked && typeof rawLinked === 'object') {
    const title = typeof rawLinked.title === 'string' ? rawLinked.title : '';
    if (!title) return null;
    return {
      id:
        typeof rawLinked.id === 'string'
          ? rawLinked.id
          : message.message_id ?? message.id ?? title,
      title,
      branch: typeof rawLinked.branch === 'string' ? rawLinked.branch : null,
      relativeTime: typeof rawLinked.relative_time === 'string' ? rawLinked.relative_time : null,
      conversationId:
        typeof rawLinked.conversation_id === 'string' ? rawLinked.conversation_id : null,
      initiativeId: typeof rawLinked.initiative_id === 'string' ? rawLinked.initiative_id : null,
    };
  }
  if (typeof meta.worktree_branch === 'string' && meta.worktree_branch.trim()) {
    return {
      id: message.message_id ?? message.id ?? meta.worktree_branch,
      title:
        typeof meta.linked_title === 'string' && meta.linked_title.trim()
          ? meta.linked_title
          : meta.worktree_branch,
      branch: meta.worktree_branch,
      relativeTime:
        typeof meta.relative_time === 'string' ? meta.relative_time : null,
    };
  }
  return null;
}

interface OptimisticMessageEntry {
  readonly message: ConversationMessage;
  readonly baselineCount: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function extractFrameEventType(frame: SseFrame): string {
  if (frame.event && frame.event !== 'message') {
    return frame.event;
  }
  if (isRecord(frame.parsedData)) {
    if (typeof frame.parsedData.event_type === 'string' && frame.parsedData.event_type) {
      return frame.parsedData.event_type;
    }
    if (typeof frame.parsedData.type === 'string' && frame.parsedData.type) {
      return frame.parsedData.type;
    }
  }
  return frame.event || 'message';
}

const ACTIVE_TURN_STATES = new Set([
  'running',
  'queued',
  'starting',
  'streaming',
  'thinking',
  'pending',
  'executing',
  'verifying',
  'waiting_user',
  'waiting_tool',
  'waiting_subagents',
]);
const TERMINAL_TURN_STATES = new Set(['completed', 'failed', 'cancelled', 'error', 'blocked']);
const TERMINAL_SSE_EVENTS = new Set([
  'turn.completed',
  'assistant.completed',
  'message.completed',
  'turn.failed',
  'turn.cancelled',
  'code_mode.completed',
  'code_mode.blocked',
]);
const STREAM_FLUSH_INTERVAL_MS = 40;
const STREAM_STALL_POLL_MS = 2500;
const MAX_PENDING_ATTACHMENTS = 10;
const MAX_STREAM_RECONNECTS = 6;

interface LiveActivityStep {
  readonly id: string;
  readonly label: string;
  readonly active: boolean;
}

function extractActivitySummary(
  frame: SseFrame,
  payload: Record<string, unknown>,
  fallback: string,
): string {
  const top = isRecord(frame.parsedData) ? frame.parsedData : null;
  if (top && typeof top.summary === 'string' && top.summary.trim()) {
    return top.summary.trim();
  }
  if (typeof payload.summary === 'string' && payload.summary.trim()) {
    return payload.summary.trim();
  }
  const toolName =
    typeof payload.tool_name === 'string' && payload.tool_name.trim()
      ? payload.tool_name.trim()
      : typeof payload.name === 'string' && payload.name.trim()
        ? payload.name.trim()
        : null;
  if (toolName) {
    return toolName;
  }
  return fallback;
}

function extractProactiveActions(message: ConversationMessage): ProactiveActionGroup | null {
  const meta = message.metadata;
  if (!meta || typeof meta !== 'object') return null;
  const raw = meta.proactive_actions as Record<string, unknown> | undefined;
  if (!raw || typeof raw !== 'object') return null;
  const groupId = typeof raw.action_group_id === 'string' ? raw.action_group_id.trim() : '';
  const rawOptions = Array.isArray(raw.options) ? raw.options : [];
  if (!groupId || rawOptions.length === 0) return null;
  const options = rawOptions
    .filter(
      (opt): opt is Record<string, unknown> =>
        Boolean(opt) &&
        typeof opt === 'object' &&
        typeof (opt as Record<string, unknown>).id === 'string' &&
        typeof (opt as Record<string, unknown>).label === 'string',
    )
    .map((opt) => {
      const decision: 'approve' | 'reject' | 'snooze' | undefined =
        opt.decision === 'approve' || opt.decision === 'reject' || opt.decision === 'snooze'
          ? opt.decision
          : undefined;
      const style: 'primary' | 'secondary' | undefined =
        opt.style === 'primary' || opt.style === 'secondary' ? opt.style : undefined;
      return {
        id: String(opt.id),
        label: String(opt.label),
        decision,
        action_type: typeof opt.action_type === 'string' ? opt.action_type : undefined,
        style,
        payload:
          opt.payload && typeof opt.payload === 'object'
            ? (opt.payload as Readonly<Record<string, unknown>>)
            : undefined,
      };
    });
  if (options.length === 0) return null;
  return {
    action_group_id: groupId,
    initiative_id: typeof raw.initiative_id === 'string' ? raw.initiative_id : null,
    objective_id: typeof raw.objective_id === 'string' ? raw.objective_id : null,
    prompt: typeof raw.prompt === 'string' ? raw.prompt : null,
    options,
    resolved_option_id: typeof raw.resolved_option_id === 'string' ? raw.resolved_option_id : null,
    resolved_at: typeof raw.resolved_at === 'string' ? raw.resolved_at : null,
    resolved_via: typeof raw.resolved_via === 'string' ? raw.resolved_via : null,
    resolved_by_message_id:
      typeof raw.resolved_by_message_id === 'string' ? raw.resolved_by_message_id : null,
    execution_status:
      raw.execution_status === 'approved' ||
      raw.execution_status === 'queued' ||
      raw.execution_status === 'running' ||
      raw.execution_status === 'failed'
        ? raw.execution_status
        : null,
  };
}

function extractLinkPreviews(message: ConversationMessage): readonly LinkPreviewItem[] {
  const meta = message.metadata;
  if (!meta || typeof meta !== 'object') return [];
  const raw = meta.link_previews;
  if (!Array.isArray(raw)) return [];
  const out: LinkPreviewItem[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue;
    const rec = entry as Record<string, unknown>;
    const url = typeof rec.url === 'string' ? rec.url.trim() : '';
    const title = typeof rec.title === 'string' ? rec.title.trim() : '';
    const domain = typeof rec.domain === 'string' ? rec.domain.trim() : '';
    if (!url || !title) continue;
    out.push({
      url,
      domain,
      title,
      description: typeof rec.description === 'string' ? rec.description : null,
      thumbnail_library_item_id:
        typeof rec.thumbnail_library_item_id === 'string' ? rec.thumbnail_library_item_id : null,
    });
    if (out.length >= 3) break;
  }
  return out;
}

interface MemoMessageRowProps {
  readonly item: ConversationMessage;
  readonly msgKey: string;
  readonly pulseId: string;
  readonly client: OrinMobileClient | null;
  readonly accountScope?: string;
  readonly offline?: boolean;
  readonly dividerLabel: string | null;
  readonly isLongAssistant: boolean;
  readonly isExpanded: boolean;
  readonly displayText: string;
  readonly linkedContext: LinkedContextItem | null;
  readonly linkPreviews: readonly LinkPreviewItem[];
  readonly proactiveActions: ProactiveActionGroup | null;
  readonly isStreamingMsg: boolean;
  readonly animateEntry: boolean;
  readonly showMoreLabel: string;
  readonly showLessLabel: string;
  readonly onToggleExpand: (key: string) => void;
  readonly onOpenLinkedContext?: (item: LinkedContextItem) => void;
  readonly onProactiveActionResolved?: (response: ResolveProactiveActionResponse) => void;
  readonly onReloadConversation?: () => void;
}

const MemoMessageRow = memo(function MemoMessageRow({
  item,
  msgKey,
  pulseId,
  client,
  accountScope,
  offline,
  dividerLabel,
  isLongAssistant,
  isExpanded,
  displayText,
  linkedContext,
  linkPreviews,
  proactiveActions,
  isStreamingMsg,
  animateEntry,
  showMoreLabel,
  showLessLabel,
  onToggleExpand,
  onOpenLinkedContext,
  onProactiveActionResolved,
  onReloadConversation,
}: MemoMessageRowProps): React.ReactElement {
  const { tokens } = useTheme();
  const isUser = item.role === 'user';

  return (
    <AnimatedMessageRow animate={animateEntry}>
      <View style={styles.messageGroup}>
        {dividerLabel ? (
          <View style={styles.dividerRow}>
            <Text
              testID="chat-timestamp-divider"
              style={[
                styles.dividerText,
                {
                  color: tokens.colors.textMuted,
                  fontSize: tokens.typography.size.xs,
                },
              ]}
            >
              {dividerLabel}
            </Text>
          </View>
        ) : null}

        <View style={[styles.bubbleRow, isUser ? styles.bubbleRowUser : styles.bubbleRowPulse]}>
          <View
            testID={isUser ? 'chat-bubble-user' : 'chat-bubble-pulse'}
            style={[
              isUser ? styles.bubbleUser : styles.bubblePulseEditorial,
              isUser
                ? {
                    borderRadius: tokens.radii.bubble,
                    borderBottomRightRadius: 8,
                    backgroundColor: tokens.colors.userBubble,
                    borderColor: tokens.colors.glassBorder,
                  }
                : {
                    borderLeftColor: isStreamingMsg ? tokens.colors.accent : 'transparent',
                  },
            ]}
          >
            {isUser ? (
              <Text
                style={[
                  styles.bubbleText,
                  {
                    color: tokens.colors.userBubbleText,
                    fontSize: tokens.typography.size.md,
                    lineHeight: tokens.typography.lineHeight.md,
                  },
                ]}
              >
                {displayText}
              </Text>
            ) : (
              <MarkdownText
                content={displayText}
                textColor={tokens.colors.pulseBubbleText}
                fontSize={tokens.typography.size.md}
                lineHeight={tokens.typography.lineHeight.md}
              />
            )}

            {isLongAssistant ? (
              <Pressable
                testID="chat-show-more-button"
                accessibilityRole="button"
                onPress={() => onToggleExpand(msgKey)}
                style={styles.showMoreButton}
              >
                <Text style={[styles.showMoreText, { color: tokens.colors.accent }]}>
                  {isExpanded ? showLessLabel : showMoreLabel}
                </Text>
              </Pressable>
            ) : null}

            {linkedContext ? (
              <LinkedContextCard item={linkedContext} onPress={onOpenLinkedContext} />
            ) : null}

            {!isUser && linkPreviews.length > 0
              ? linkPreviews.map((preview, previewIdx) => (
                  <LinkPreviewCard
                    key={`${msgKey}-preview-${previewIdx}`}
                    item={preview}
                    client={client}
                    pulseId={pulseId}
                    accountScope={accountScope}
                    testID={`chat-link-preview-${previewIdx}`}
                  />
                ))
              : null}

            {!isUser && proactiveActions && !isStreamingMsg ? (
              <ProactiveActionBlock
                pulseId={pulseId}
                messageId={item.message_id ?? item.id ?? msgKey}
                group={proactiveActions}
                client={client}
                offline={offline}
                onResolved={(_option, response) => onProactiveActionResolved?.(response)}
                onConflictReload={onReloadConversation}
              />
            ) : null}
          </View>
        </View>
      </View>
    </AnimatedMessageRow>
  );
});

function AnimatedMessageRow({
  children,
  animate = true,
}: {
  readonly children: React.ReactNode;
  readonly animate?: boolean;
}): React.ReactElement {
  const opacity = useSharedValue(animate ? 0 : 1);
  const translateY = useSharedValue(animate ? 10 : 0);

  useEffect(() => {
    if (!animate) return;
    opacity.value = withTiming(1, { duration: 240, easing: Easing.inOut(Easing.ease) });
    translateY.value = withSpring(0);
  }, [animate, opacity, translateY]);

  const animStyle = useAnimatedStyle(() => ({
    opacity: opacity.value,
    transform: [{ translateY: translateY.value }],
  }));

  return <Animated.View style={animStyle}>{children}</Animated.View>;
}

function PulseThinkingWave({
  label,
  accentColor,
  textColor,
}: {
  readonly label: string;
  readonly accentColor: string;
  readonly textColor: string;
}): React.ReactElement {
  const dot1 = useSharedValue(0.35);
  const dot2 = useSharedValue(0.35);
  const dot3 = useSharedValue(0.35);

  useEffect(() => {
    dot1.value = withRepeat(
      withSequence(
        withTiming(1, { duration: 420, easing: Easing.inOut(Easing.ease) }),
        withTiming(0.3, { duration: 420, easing: Easing.inOut(Easing.ease) }),
      ),
      -1,
      true,
    );
    dot2.value = withRepeat(
      withSequence(
        withTiming(0.3, { duration: 160 }),
        withTiming(1, { duration: 420, easing: Easing.inOut(Easing.ease) }),
        withTiming(0.3, { duration: 420, easing: Easing.inOut(Easing.ease) }),
      ),
      -1,
      true,
    );
    dot3.value = withRepeat(
      withSequence(
        withTiming(0.3, { duration: 320 }),
        withTiming(1, { duration: 420, easing: Easing.inOut(Easing.ease) }),
        withTiming(0.3, { duration: 420, easing: Easing.inOut(Easing.ease) }),
      ),
      -1,
      true,
    );
  }, [dot1, dot2, dot3]);

  const s1 = useAnimatedStyle(() => ({
    opacity: dot1.value,
    transform: [{ scale: 0.78 + dot1.value * 0.34 }],
  }));
  const s2 = useAnimatedStyle(() => ({
    opacity: dot2.value,
    transform: [{ scale: 0.78 + dot2.value * 0.34 }],
  }));
  const s3 = useAnimatedStyle(() => ({
    opacity: dot3.value,
    transform: [{ scale: 0.78 + dot3.value * 0.34 }],
  }));

  return (
    <View style={styles.typingRow} testID="chat-typing-indicator">
      <View style={styles.typingDotsRow}>
        <Animated.View style={[styles.typingDot, { backgroundColor: accentColor }, s1]} />
        <Animated.View style={[styles.typingDot, { backgroundColor: accentColor }, s2]} />
        <Animated.View style={[styles.typingDot, { backgroundColor: accentColor }, s3]} />
      </View>
      <Text style={{ color: textColor, fontSize: 13 }}>{label}</Text>
    </View>
  );
}

/**
 * Lightweight native dot thumbnail safe inside Android Modals (zero Skia Canvas).
 */
function PulseDotBadge({
  pulse,
  size = 34,
}: {
  readonly pulse: PulseInstance;
  readonly size?: number;
}): React.ReactElement {
  const visual = useMemo(
    () => resolvePulseAvatarVisual(pulse.mascot_family, pulse.mascot_preset, pulse.mascot_config),
    [pulse.mascot_config, pulse.mascot_family, pulse.mascot_preset],
  );
  const { palette } = visual;
  return (
    <View
      style={[
        styles.dotBadgeOuter,
        {
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: palette.mid,
          borderColor: palette.rim,
        },
      ]}
    >
      <View
        style={[
          styles.dotBadgeHighlight,
          {
            width: Math.max(6, size * 0.24),
            height: Math.max(6, size * 0.24),
            borderRadius: Math.max(3, size * 0.12),
            top: size * 0.16,
            left: size * 0.2,
          },
        ]}
      />
      <View style={styles.dotBadgeEyes}>
        <View style={[styles.dotBadgeEye, { backgroundColor: palette.feature }]} />
        <View style={[styles.dotBadgeEye, { backgroundColor: palette.feature }]} />
      </View>
    </View>
  );
}

function extractFramePayload(frame: SseFrame): Record<string, unknown> {
  if (!isRecord(frame.parsedData)) {
    return {};
  }
  if (isRecord(frame.parsedData.payload)) {
    return frame.parsedData.payload;
  }
  return frame.parsedData;
}

function extractFrameTurnId(frame: SseFrame, payload: Record<string, unknown>): string | null {
  if (typeof payload.turn_id === 'string' && payload.turn_id.trim()) {
    return payload.turn_id.trim();
  }
  if (
    isRecord(payload.data) &&
    typeof payload.data.turn_id === 'string' &&
    payload.data.turn_id.trim()
  ) {
    return payload.data.turn_id.trim();
  }
  if (isRecord(frame.parsedData)) {
    if (typeof frame.parsedData.turn_id === 'string' && frame.parsedData.turn_id.trim()) {
      return frame.parsedData.turn_id.trim();
    }
    if (
      isRecord(frame.parsedData.data) &&
      typeof frame.parsedData.data.turn_id === 'string' &&
      frame.parsedData.data.turn_id.trim()
    ) {
      return frame.parsedData.data.turn_id.trim();
    }
  }
  return null;
}

export function PulseChatScreen({
  activePulse,
  conversationId,
  activityCursor = null,
  messages,
  turns = [],
  client,
  pulses = [],
  isTyping = false,
  initialDraft = '',
  initialAttachment = null,
  onInitialAttachmentConsumed,
  hideHeader = false,
  dockVisible = false,
  accountScope,
  offline = false,
  onMessageSent,
  onTurnCompleted,
  onProactiveActionResolved,
  onReloadConversation,
  onOpenVoice,
  onOpenHub,
  onSelectPulse,
  onOpenLinkedContext,
  onAttach,
}: PulseChatScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t, locale } = useI18n();
  const insets = useSafeAreaInsets();

  const [draft, setDraft] = useState(initialDraft);
  const [optimisticEntries, setOptimisticEntries] = useState<OptimisticMessageEntry[]>([]);
  const [streamingReply, setStreamingReply] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [attachOpen, setAttachOpen] = useState(false);
  const [pendingAttachments, setPendingAttachments] = useState<readonly PendingAttachment[]>(
    () => (initialAttachment ? [initialAttachment] : []),
  );
  const consumedAttachmentIdRef = useRef<string | null>(initialAttachment?.id ?? null);
  const prevConvContextRef = useRef<string>(`${activePulse.pulse_id}::${conversationId ?? ''}`);
  const [uploadingAttachments, setUploadingAttachments] = useState(false);
  const [composerHeight, setComposerHeight] = useState(64);
  const [liveActivityLabel, setLiveActivityLabel] = useState<string | null>(null);
  const [liveSteps, setLiveSteps] = useState<readonly LiveActivityStep[]>([]);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [showJumpToBottom, setShowJumpToBottom] = useState(false);

  const listRef = useRef<FlatList<ConversationMessage> | null>(null);
  const isMountedRef = useRef(true);
  const showJumpToBottomRef = useRef(false);
  const hasInitialScrolledRef = useRef(false);
  const seenMsgIdsRef = useRef<Set<string>>(new Set());
  const visibleMessagesRef = useRef<readonly ConversationMessage[]>([]);
  const streamAbortRef = useRef<AbortController | null>(null);
  const activeStreamConvRef = useRef<string | null>(null);
  const activeStreamTurnRef = useRef<string | null>(null);
  const lastStreamEventAtRef = useRef<number>(0);
  const pendingStreamReplyRef = useRef<string | null>(null);
  const streamFlushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const activityCursorRef = useRef<string | null>(activityCursor);
  if (activityCursor && activityCursor !== '0') {
    activityCursorRef.current = activityCursor;
  } else if (activityCursorRef.current === null && activityCursor) {
    activityCursorRef.current = activityCursor;
  }
  const localMsgSeqRef = useRef(0);
  const onTurnCompletedRef = useRef(onTurnCompleted);
  onTurnCompletedRef.current = onTurnCompleted;

  const updateJumpToBottom = useCallback((visible: boolean) => {
    if (showJumpToBottomRef.current === visible) return;
    showJumpToBottomRef.current = visible;
    setShowJumpToBottom(visible);
  }, []);

  const scrollToBottomNow = useCallback((animated: boolean) => {
    const list = listRef.current;
    if (!list || typeof list.scrollToEnd !== 'function') return;
    try {
      list.scrollToEnd({ animated });
    } catch {
      // Safe fallback in unit test environments.
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  // Hardware Android Back dismisses in-tree drawer / attachment overlays cleanly.
  useEffect(() => {
    if ((!drawerOpen && !attachOpen) || typeof BackHandler?.addEventListener !== 'function') {
      return undefined;
    }
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (attachOpen) {
        setAttachOpen(false);
        return true;
      }
      if (drawerOpen) {
        setDrawerOpen(false);
        return true;
      }
      return false;
    });
    return () => {
      sub?.remove?.();
    };
  }, [attachOpen, drawerOpen]);

  useEffect(() => {
    if (initialDraft.trim().length > 0) {
      setDraft(initialDraft);
    }
  }, [initialDraft]);

  const clearStreamFlushTimer = useCallback(() => {
    if (streamFlushTimerRef.current !== null) {
      clearTimeout(streamFlushTimerRef.current);
      streamFlushTimerRef.current = null;
    }
  }, []);

  const stopActiveStream = useCallback(() => {
    clearStreamFlushTimer();
    pendingStreamReplyRef.current = null;
    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
    }
    activeStreamConvRef.current = null;
    activeStreamTurnRef.current = null;
    if (isMountedRef.current) {
      setIsStreaming(false);
      setLiveActivityLabel(null);
      setLiveSteps([]);
    }
  }, [clearStreamFlushTimer]);

  // Abort active SSE stream and reset transient chat state on unmount or conversation/pulse switch.
  useEffect(() => {
    const nextContext = `${activePulse.pulse_id}::${conversationId ?? ''}`;
    const switchedContext = prevConvContextRef.current !== nextContext;
    prevConvContextRef.current = nextContext;

    setOptimisticEntries([]);
    setStreamingReply(null);
    setLiveActivityLabel(null);
    setLiveSteps([]);
    if (switchedContext) {
      setPendingAttachments([]);
    }
    setDrawerOpen(false);
    setAttachOpen(false);
    updateJumpToBottom(false);
    hasInitialScrolledRef.current = false;
    seenMsgIdsRef.current = new Set();
    return () => {
      stopActiveStream();
    };
  }, [activePulse.pulse_id, conversationId, stopActiveStream, updateJumpToBottom]);

  useEffect(() => {
    if (!initialAttachment) return;
    if (consumedAttachmentIdRef.current !== initialAttachment.id) {
      consumedAttachmentIdRef.current = initialAttachment.id;
      setPendingAttachments((prev) => {
        if (prev.some((item) => item.id === initialAttachment.id)) {
          return prev;
        }
        return [...prev, initialAttachment].slice(0, MAX_PENDING_ATTACHMENTS);
      });
    }
    onInitialAttachmentConsumed?.();
  }, [initialAttachment, onInitialAttachmentConsumed]);

  const startConversationStream = useCallback(
    async (
      targetConversationId: string,
      options?: { readonly expectedTurnId?: string | null; readonly after?: string | null },
    ) => {
      if (
        !client ||
        (typeof client.streamConversationEvents !== 'function' &&
          typeof client.openConversationEvents !== 'function')
      ) {
        return;
      }

      stopActiveStream();
      const controller = new AbortController();
      streamAbortRef.current = controller;
      activeStreamConvRef.current = targetConversationId;
      const expectedTurnId = options?.expectedTurnId?.trim() || null;
      activeStreamTurnRef.current = expectedTurnId;
      lastStreamEventAtRef.current = Date.now();
      setIsStreaming(true);
      setStreamingReply('');
      setLiveActivityLabel(t('chat.typing', { name: activePulse.display_name }));
      setLiveSteps([]);

      let currentAfterCursor: string | undefined =
        options?.after ?? activityCursorRef.current ?? undefined;
      let accumulated = '';
      let turnFinished = false;
      let needsResync = false;
      let stepSeq = 0;

      const scheduleFlush = (nextText: string, immediate = false) => {
        pendingStreamReplyRef.current = nextText;
        if (immediate) {
          clearStreamFlushTimer();
          setStreamingReply(nextText);
          return;
        }
        if (streamFlushTimerRef.current === null) {
          streamFlushTimerRef.current = setTimeout(() => {
            streamFlushTimerRef.current = null;
            if (pendingStreamReplyRef.current !== null && !controller.signal.aborted) {
              setStreamingReply(pendingStreamReplyRef.current);
            }
          }, STREAM_FLUSH_INTERVAL_MS);
        }
      };

      const pushLiveStep = (label: string, active: boolean) => {
        const clean = label.trim();
        if (!clean) return;
        stepSeq += 1;
        const stepId = `step-${stepSeq}`;
        setLiveSteps((prev) => {
          const settled = prev.map((item) => (item.active ? { ...item, active: false } : item));
          return [...settled.slice(-2), { id: stepId, label: clean, active }];
        });
      };

      const handleFrame = (frame: SseFrame): boolean => {
        lastStreamEventAtRef.current = Date.now();
        const top = isRecord(frame.parsedData) ? frame.parsedData : null;
        if (top && typeof top.cursor === 'string' && top.cursor.trim()) {
          currentAfterCursor = top.cursor.trim();
          activityCursorRef.current = currentAfterCursor;
        } else if (frame.id && frame.id.trim()) {
          // Keep cursor in sync when server emits event IDs.
          if (top && typeof top.sequence === 'number') {
            currentAfterCursor = String(top.sequence);
          }
        }

        const eventType = extractFrameEventType(frame);
        const payload = extractFramePayload(frame);
        const frameTurnId = extractFrameTurnId(frame, payload);

        if (eventType === 'resync') {
          needsResync = true;
          return true;
        }

        if (eventType === 'heartbeat') {
          if (typeof payload.cursor === 'string' && payload.cursor.trim()) {
            currentAfterCursor = payload.cursor.trim();
            activityCursorRef.current = currentAfterCursor;
          }
          return false;
        }

        if (expectedTurnId && frameTurnId && frameTurnId !== expectedTurnId) {
          return false;
        }

        if (
          eventType === 'message.delta' ||
          eventType === 'assistant.delta' ||
          eventType === 'text.delta' ||
          eventType === 'text_delta' ||
          eventType === 'response.delta' ||
          (eventType === 'message' && typeof payload.delta === 'string')
        ) {
          const chunk =
            typeof payload.delta === 'string'
              ? payload.delta
              : typeof payload.content === 'string'
                ? payload.content
                : typeof payload.text === 'string'
                  ? payload.text
                  : '';
          if (chunk) {
            accumulated += chunk;
            setLiveActivityLabel(t('chat.respondingStatus', { name: activePulse.display_name }));
            scheduleFlush(accumulated, false);
          }
          return false;
        }

        if (eventType === 'agent.thought_delta' || eventType === 'thinking.delta') {
          setLiveActivityLabel(t('chat.thinking'));
          return false;
        }

        if (eventType === 'tool.started' || eventType === 'tool.progressed' || eventType === 'tool.requested') {
          const fallbackLabel = t('chat.toolRunning', {
            tool:
              typeof payload.tool_name === 'string' && payload.tool_name.trim()
                ? payload.tool_name.trim()
                : typeof payload.name === 'string' && payload.name.trim()
                  ? payload.name.trim()
                  : 'ferramenta',
          });
          const summary = extractActivitySummary(frame, payload, fallbackLabel);
          setLiveActivityLabel(summary);
          if (eventType === 'tool.started') {
            pushLiveStep(summary, true);
          }
          return false;
        }

        if (eventType === 'tool.finished') {
          setLiveSteps((prev) => prev.map((item) => (item.active ? { ...item, active: false } : item)));
          setLiveActivityLabel(t('chat.thinking'));
          return false;
        }

        if (eventType === 'message.reset') {
          const full =
            typeof payload.content === 'string'
              ? payload.content
              : typeof payload.text === 'string'
                ? payload.text
                : null;
          if (full !== null) {
            accumulated = full;
            scheduleFlush(full, true);
          }
          return false;
        }

        if (eventType === 'assistant.segments_finalized') {
          const full =
            typeof payload.content === 'string'
              ? payload.content
              : typeof payload.text === 'string'
                ? payload.text
                : null;
          if (full && (!accumulated || full.length >= accumulated.length)) {
            accumulated = full;
            scheduleFlush(full, true);
          }
          return false;
        }

        if (TERMINAL_SSE_EVENTS.has(eventType)) {
          const finalText =
            typeof payload.content === 'string'
              ? payload.content
              : typeof payload.text === 'string'
                ? payload.text
                : null;
          if (finalText && (!accumulated || finalText.length >= accumulated.length)) {
            accumulated = finalText;
            scheduleFlush(finalText, true);
          } else if (accumulated) {
            scheduleFlush(accumulated, true);
          }
          turnFinished = true;
          setIsStreaming(false);
          setLiveActivityLabel(null);
          setLiveSteps([]);
          return true;
        }

        return false;
      };

      const runSingleAttempt = async (): Promise<void> => {
        if (typeof client.streamConversationEvents === 'function') {
          await client.streamConversationEvents(targetConversationId, {
            after: currentAfterCursor,
            signal: controller.signal,
            onFrame: handleFrame,
          });
          return;
        }
        const response = await client.openConversationEvents(targetConversationId, {
          after: currentAfterCursor,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;

        const parser = new SseFrameParser();
        const streamable = response as Response & {
          body?: {
            getReader?: () => { read(): Promise<{ value?: Uint8Array; done: boolean }> };
          } | null;
        };

        if (streamable.body && typeof streamable.body.getReader === 'function') {
          const reader = streamable.body.getReader();
          const DecoderCtor = (
            globalThis as unknown as {
              TextDecoder?: new () => {
                decode(input: Uint8Array, opts?: { stream?: boolean }): string;
              };
            }
          ).TextDecoder;
          const decoder = DecoderCtor ? new DecoderCtor() : null;

          while (!controller.signal.aborted && !turnFinished && !needsResync) {
            const { value, done } = await reader.read();
            if (done) break;
            if (value) {
              const text = decoder
                ? decoder.decode(value, { stream: true })
                : String.fromCharCode(...Array.from(value));
              for (const frame of parser.feed(text)) {
                if (handleFrame(frame)) {
                  break;
                }
              }
            }
          }
        } else if (typeof response.text === 'function') {
          const text = await response.text();
          for (const frame of parser.feed(text)) {
            if (handleFrame(frame)) {
              break;
            }
          }
        }
      };

      try {
        for (let attempt = 0; attempt <= MAX_STREAM_RECONNECTS; attempt += 1) {
          if (controller.signal.aborted || turnFinished) break;
          needsResync = false;
          try {
            await runSingleAttempt();
          } catch {
            // Transient disconnect; check persisted turn state before deciding whether to reconnect.
          }
          if (controller.signal.aborted || turnFinished) break;

          // If `getConversation` is unavailable (e.g. minimal test mocks), finish cleanly after one attempt.
          if (typeof client.getConversation !== 'function') {
            break;
          }

          try {
            const snap = await client.getConversation(targetConversationId);
            if (snap.activity_cursor && (needsResync || !currentAfterCursor)) {
              currentAfterCursor = snap.activity_cursor;
              activityCursorRef.current = snap.activity_cursor;
            }
            const snapTurns = snap.turns ?? [];
            const trackedTurn = expectedTurnId
              ? snapTurns.find((item) => item.turn_id === expectedTurnId)
              : null;
            const trackedState = trackedTurn?.state ?? trackedTurn?.status;
            const trackedIsTerminal =
              typeof trackedState === 'string' && TERMINAL_TURN_STATES.has(trackedState);
            const hasRunningTurn = snapTurns.some((item) => {
              const st = item.state ?? item.status;
              return typeof st === 'string' && !TERMINAL_TURN_STATES.has(st);
            });
            // Project any persisted streaming content from the snapshot before reconnecting.
            const liveMsg = [...(snap.messages ?? [])]
              .reverse()
              .find(
                (msg) =>
                  msg.role === 'assistant' &&
                  (!expectedTurnId || msg.turn_id === expectedTurnId) &&
                  msg.content.trim().length > 0,
              );
            if (liveMsg && liveMsg.content.length > accumulated.length) {
              accumulated = liveMsg.content;
              scheduleFlush(accumulated, true);
            }
            if (trackedIsTerminal || !hasRunningTurn) {
              turnFinished = true;
              break;
            }
          } catch {
            break;
          }

          if (attempt < MAX_STREAM_RECONNECTS && !controller.signal.aborted && !turnFinished) {
            const delayMs = Math.min(2000, 600 * (attempt + 1));
            await new Promise<void>((resolve) => {
              const timer = setTimeout(resolve, delayMs);
              controller.signal.addEventListener(
                'abort',
                () => {
                  clearTimeout(timer);
                  resolve();
                },
                { once: true },
              );
            });
          }
        }
      } finally {
        clearStreamFlushTimer();
        if (pendingStreamReplyRef.current !== null && !controller.signal.aborted && isMountedRef.current) {
          setStreamingReply(pendingStreamReplyRef.current);
        }
        if (streamAbortRef.current === controller) {
          streamAbortRef.current = null;
          activeStreamConvRef.current = null;
          activeStreamTurnRef.current = null;
        }
        if (!controller.signal.aborted && isMountedRef.current) {
          setIsStreaming(false);
          setLiveActivityLabel(null);
          setLiveSteps([]);
          onTurnCompletedRef.current?.(targetConversationId);
        }
      }
    },
    [activePulse.display_name, clearStreamFlushTimer, client, stopActiveStream, t],
  );

  // If the loaded conversation already has an active running/queued turn, attach to its SSE stream.
  const activeRunningTurn = useMemo(
    () =>
      [...turns]
        .reverse()
        .find((turn) => {
          const turnState = turn.state ?? turn.status;
          return typeof turnState === 'string' && ACTIVE_TURN_STATES.has(turnState);
        }) ?? null,
    [turns],
  );

  useEffect(() => {
    if (
      activeRunningTurn &&
      conversationId &&
      client &&
      activeStreamConvRef.current !== conversationId
    ) {
      void startConversationStream(conversationId, {
        expectedTurnId: activeRunningTurn.turn_id ?? null,
      });
    }
  }, [activeRunningTurn, client, conversationId, startConversationStream]);

  // Reconcile stuck typing/streaming state when persisted turns/messages show the tracked turn settled.
  useEffect(() => {
    if (!isStreaming) return;
    const trackedTurnId = activeStreamTurnRef.current;
    if (trackedTurnId) {
      const matchedTurn = turns.find((turn) => turn.turn_id === trackedTurnId);
      const turnState = matchedTurn?.state ?? matchedTurn?.status;
      if (typeof turnState === 'string' && TERMINAL_TURN_STATES.has(turnState)) {
        stopActiveStream();
        if (conversationId) {
          onTurnCompletedRef.current?.(conversationId);
        }
        return;
      }
      const hasCompletedAssistantForTurn = messages.some(
        (msg) =>
          msg.role === 'assistant' &&
          msg.turn_id === trackedTurnId &&
          msg.content.trim().length > 0 &&
          (msg.status === 'completed' || msg.status === undefined),
      );
      if (hasCompletedAssistantForTurn) {
        stopActiveStream();
        if (conversationId) {
          onTurnCompletedRef.current?.(conversationId);
        }
      }
    }
  }, [conversationId, isStreaming, messages, stopActiveStream, turns]);

  // Safety stall-watcher: if SSE is buffered by a proxy or drops the terminal event,
  // project live partial content/activity from the server snapshot and settle when done.
  useEffect(() => {
    if (!isStreaming || !client || !conversationId || typeof client.getConversation !== 'function') {
      return undefined;
    }
    const timer = setInterval(() => {
      if (Date.now() - lastStreamEventAtRef.current < STREAM_STALL_POLL_MS) {
        return;
      }
      const trackedTurnId = activeStreamTurnRef.current;
      void client
        .getConversation(conversationId)
        .then((record) => {
          const recordTurns = record.turns ?? [];
          const hasAnyRunning = recordTurns.some((turn) => {
            const st = turn.state ?? turn.status;
            return typeof st === 'string' && !TERMINAL_TURN_STATES.has(st);
          });
          const trackedTurn = trackedTurnId
            ? recordTurns.find((turn) => turn.turn_id === trackedTurnId)
            : null;
          const trackedState = trackedTurn?.state ?? trackedTurn?.status;
          const trackedSettled =
            typeof trackedState === 'string' && TERMINAL_TURN_STATES.has(trackedState);

          // Project partial streaming content & latest tool activity if SSE frames were buffered.
          const liveAssistant = [...(record.messages ?? [])]
            .reverse()
            .find(
              (msg) =>
                msg.role === 'assistant' &&
                (!trackedTurnId || msg.turn_id === trackedTurnId) &&
                msg.content.trim().length > 0,
            );
          if (liveAssistant && liveAssistant.content.length > (pendingStreamReplyRef.current?.length ?? 0)) {
            pendingStreamReplyRef.current = liveAssistant.content;
            setStreamingReply(liveAssistant.content);
          }

          const activities = record.activities ?? [];
          const latestActivity = [...activities]
            .reverse()
            .find(
              (act) =>
                (!trackedTurnId || act.turn_id === trackedTurnId) &&
                (act.event_type === 'tool.started' ||
                  act.event_type === 'tool.progressed' ||
                  act.event_type === 'agent.thought_delta'),
            );
          if (latestActivity?.summary && latestActivity.summary.trim()) {
            setLiveActivityLabel(latestActivity.summary.trim());
          }

          if (trackedSettled || (!trackedTurn && !hasAnyRunning && recordTurns.length > 0)) {
            stopActiveStream();
            onTurnCompletedRef.current?.(conversationId);
          }
        })
        .catch(() => undefined);
    }, STREAM_STALL_POLL_MS);
    return () => clearInterval(timer);
  }, [client, conversationId, isStreaming, stopActiveStream]);

  // Prune optimistic entries once server messages include them (by id or content count).
  useEffect(() => {
    setOptimisticEntries((prev) => {
      if (prev.length === 0) return prev;
      const serverIds = new Set(
        messages.map((m) => m.message_id ?? m.id).filter((id): id is string => Boolean(id)),
      );
      const serverUserContentCounts = new Map<string, number>();
      for (const msg of messages) {
        if (msg.role === 'user') {
          const key = msg.content.trim();
          serverUserContentCounts.set(key, (serverUserContentCounts.get(key) ?? 0) + 1);
        }
      }
      const next = prev.filter((entry) => {
        const msgId = entry.message.message_id ?? entry.message.id;
        if (msgId && serverIds.has(msgId)) return false;
        const count = serverUserContentCounts.get(entry.message.content.trim()) ?? 0;
        return count <= entry.baselineCount;
      });
      return next.length === prev.length ? prev : next;
    });
  }, [messages]);

  // Clear finished streaming preview once server assistant message arrives with the same content.
  useEffect(() => {
    if (isStreaming || !streamingReply) return;
    const trimmedReply = streamingReply.trim();
    if (!trimmedReply) {
      setStreamingReply(null);
      return;
    }
    const alreadyInServer = messages.some(
      (msg) => msg.role === 'assistant' && msg.content.trim() === trimmedReply,
    );
    if (alreadyInServer) {
      setStreamingReply(null);
    }
  }, [isStreaming, messages, streamingReply]);

  const turnById = useMemo(() => {
    const map = new Map<string, ConversationTurn>();
    for (const turn of turns) {
      map.set(turn.turn_id, turn);
    }
    return map;
  }, [turns]);

  const visibleMessages = useMemo(() => {
    const filtered = messages.filter(
      (msg) =>
        (msg.role === 'user' || msg.role === 'assistant') && !isInternalSystemMessage(msg),
    );
    const serverIds = new Set(
      filtered.map((m) => m.message_id ?? m.id).filter((id): id is string => Boolean(id)),
    );
    const serverUserContentCounts = new Map<string, number>();
    for (const msg of filtered) {
      if (msg.role === 'user') {
        const key = msg.content.trim();
        serverUserContentCounts.set(key, (serverUserContentCounts.get(key) ?? 0) + 1);
      }
    }

    const dedupedOptimistic = optimisticEntries
      .filter((entry) => {
        const msgId = entry.message.message_id ?? entry.message.id;
        if (msgId && serverIds.has(msgId)) return false;
        const count = serverUserContentCounts.get(entry.message.content.trim()) ?? 0;
        return count <= entry.baselineCount;
      })
      .map((entry) => entry.message);

    const combined: ConversationMessage[] = [...filtered, ...dedupedOptimistic];

    const trimmedStreaming = streamingReply?.trim() ?? '';
    if (trimmedStreaming) {
      const lastAssistant = [...filtered].reverse().find((m) => m.role === 'assistant');
      const alreadyRendered =
        !isStreaming && lastAssistant && lastAssistant.content.trim() === trimmedStreaming;
      if (!alreadyRendered) {
        combined.push({
          message_id: 'streaming-assistant',
          role: 'assistant',
          content: streamingReply ?? '',
        });
      }
    }

    return combined;
  }, [isStreaming, messages, optimisticEntries, streamingReply]);

  visibleMessagesRef.current = visibleMessages;

  // Scroll to the bottom strictly once when entering a chat with messages.
  // Never auto-scroll on subsequent message arrivals, streaming chunks, layout or content size changes.
  useEffect(() => {
    if (visibleMessages.length === 0 || hasInitialScrolledRef.current) return;
    hasInitialScrolledRef.current = true;
    scrollToBottomNow(false);
  }, [activePulse.pulse_id, conversationId, scrollToBottomNow, visibleMessages.length]);

  const handleListScroll = useCallback(
    (event: NativeSyntheticEvent<NativeScrollEvent>) => {
      const { contentOffset, contentSize, layoutMeasurement } = event.nativeEvent;
      const distanceFromBottom =
        contentSize.height - (contentOffset.y + layoutMeasurement.height);
      const isNearBottom = distanceFromBottom <= 96;
      updateJumpToBottom(!isNearBottom && contentSize.height > layoutMeasurement.height + 140);
    },
    [updateJumpToBottom],
  );

  const hasText = draft.trim().length > 0;
  const canSend = (hasText || pendingAttachments.length > 0) && !sending && !uploadingAttachments;

  const handlePickAttachment = useCallback(
    async (source: AttachmentSource) => {
      setAttachOpen(false);
      setSendError(null);
      if (onAttach) {
        onAttach(source);
        return;
      }
      const picked = await pickAttachmentFromSource(source);
      if (picked.status === 'canceled') return;
      if (picked.status === 'permission_denied') {
        setSendError(
          picked.source === 'camera'
            ? t('chat.attachCameraPermissionDenied')
            : t('chat.attachGalleryPermissionDenied'),
        );
        return;
      }
      if (picked.status === 'error') {
        setSendError(t('chat.attachFailed'));
        return;
      }
      setPendingAttachments((prev) =>
        [...prev, ...picked.items].slice(0, MAX_PENDING_ATTACHMENTS),
      );
    },
    [onAttach, t],
  );

  const handleRemoveAttachment = useCallback((id: string) => {
    setPendingAttachments((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const handleSend = async () => {
    const trimmed = draft.trim();
    const attachmentsToSend = [...pendingAttachments];
    if ((!trimmed && attachmentsToSend.length === 0) || sending || uploadingAttachments) return;
    setSendError(null);
    setSending(true);
    setDraft('');
    setPendingAttachments([]);

    const displayUserText =
      trimmed ||
      t('chat.attachmentSentLabel', {
        names: attachmentsToSend.map((item) => item.name).join(', '),
      });

    const serverMatchingCount = messages.filter(
      (msg) =>
        msg.role === 'user' &&
        !isInternalSystemMessage(msg) &&
        msg.content.trim() === displayUserText,
    ).length;

    localMsgSeqRef.current += 1;
    const localMsg: ConversationMessage = {
      message_id: `local-${Date.now()}-${localMsgSeqRef.current}`,
      role: 'user',
      content: displayUserText,
      created_at: new Date().toISOString(),
    };
    setOptimisticEntries((prev) => {
      const pendingMatchingCount = prev.filter(
        (entry) => entry.message.role === 'user' && entry.message.content.trim() === displayUserText,
      ).length;
      return [
        ...prev,
        { message: localMsg, baselineCount: serverMatchingCount + pendingMatchingCount },
      ];
    });
    void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => undefined);

    try {
      let targetConversationId = conversationId;
      if (!targetConversationId && client) {
        const ensured = await client.ensurePulseConversation(activePulse.pulse_id);
        targetConversationId = ensured.conversation_id;
      }

      const uploadedIds: string[] = [];
      if (attachmentsToSend.length > 0 && client && typeof client.uploadFile === 'function') {
        setUploadingAttachments(true);
        try {
          for (const att of attachmentsToSend) {
            const uploaded = await client.uploadFile({
              uri: att.uri,
              name: att.name,
              mimeType: att.mimeType,
            });
            uploadedIds.push(uploaded.upload_id);
          }
        } finally {
          setUploadingAttachments(false);
        }
      }

      if (client && targetConversationId) {
        const sent = await client.sendPulseMessage(targetConversationId, {
          message: trimmed,
          ...(uploadedIds.length > 0 ? { attachments: uploadedIds } : {}),
        });
        void onMessageSent?.(displayUserText, targetConversationId);
        void startConversationStream(targetConversationId, {
          expectedTurnId: sent?.turn_id ?? null,
        });
      } else if (targetConversationId) {
        await onMessageSent?.(displayUserText, targetConversationId);
      }
    } catch {
      setSendError(attachmentsToSend.length > 0 ? t('chat.attachFailed') : t('chat.sendFailed'));
      setDraft(trimmed);
      setPendingAttachments(attachmentsToSend);
      setOptimisticEntries((prev) =>
        prev.filter((item) => item.message.message_id !== localMsg.message_id),
      );
    } finally {
      setUploadingAttachments(false);
      setSending(false);
    }
  };

  const toggleExpand = useCallback((key: string) => {
    setExpandedIds((prev) => ({ ...prev, [key]: !prev[key] }));
  }, []);

  const resolveMessageTimestamp = useCallback(
    (msg: ConversationMessage, index: number): string | null => {
      if (msg.created_at) return msg.created_at;
      if (msg.turn_id) {
        return turnById.get(msg.turn_id)?.created_at ?? null;
      }
      if (msg.role === 'user') {
        const nextMsg = visibleMessagesRef.current[index + 1];
        if (nextMsg?.turn_id) {
          return turnById.get(nextMsg.turn_id)?.created_at ?? null;
        }
        if (nextMsg?.created_at) {
          return nextMsg.created_at;
        }
      }
      return null;
    },
    [turnById],
  );

  const keyExtractor = useCallback(
    (item: ConversationMessage, idx: number) => item.message_id ?? item.id ?? `msg-${idx}`,
    [],
  );

  const showMoreLabel = t('chat.showMore');
  const showLessLabel = t('chat.showLess');

  const renderMessageItem = useCallback(
    ({
      item,
      index,
    }: {
      item: ConversationMessage;
      index: number;
    }): React.ReactElement => {
      const listSnapshot = visibleMessagesRef.current;
      const msgKey = item.message_id ?? item.id ?? `msg-${index}`;
      const isUser = item.role === 'user';
      const currentTs = resolveMessageTimestamp(item, index);
      const prevTs =
        index > 0 && listSnapshot[index - 1]
          ? resolveMessageTimestamp(listSnapshot[index - 1], index - 1)
          : null;
      const currentDate = parseUtcAwareDate(currentTs);
      const prevDate = parseUtcAwareDate(prevTs);
      const showDivider =
        Boolean(currentDate) &&
        (index === 0 ||
          !prevDate ||
          Math.abs(currentDate!.getTime() - prevDate.getTime()) > 25 * 60_000);
      const dividerLabel = showDivider ? formatChatTimestampDivider(currentTs, locale, t) : null;

      const isStreamingMsg = item.message_id === 'streaming-assistant';
      const isLongAssistant = !isUser && !isStreamingMsg && item.content.length > LONG_MESSAGE_THRESHOLD;
      const isExpanded = Boolean(expandedIds[msgKey]);
      const displayText =
        isLongAssistant && !isExpanded
          ? `${item.content.slice(0, LONG_MESSAGE_THRESHOLD).trimEnd()}...`
          : item.content;

      const linkedContext = extractLinkedContext(item);
      const linkPreviews = isUser ? [] : extractLinkPreviews(item);
      const proactiveActions = isUser ? null : extractProactiveActions(item);
      const isNewEntry = !seenMsgIdsRef.current.has(msgKey);
      if (isNewEntry) {
        seenMsgIdsRef.current.add(msgKey);
      }
      const shouldAnimateEntry =
        isNewEntry &&
        (Boolean(item.message_id?.startsWith('local-')) ||
          (hasInitialScrolledRef.current && index === listSnapshot.length - 1));

      return (
        <MemoMessageRow
          item={item}
          msgKey={msgKey}
          pulseId={activePulse.pulse_id}
          client={client}
          accountScope={accountScope}
          offline={offline}
          dividerLabel={dividerLabel}
          isLongAssistant={isLongAssistant}
          isExpanded={isExpanded}
          displayText={displayText}
          linkedContext={linkedContext}
          linkPreviews={linkPreviews}
          proactiveActions={proactiveActions}
          isStreamingMsg={isStreamingMsg}
          animateEntry={shouldAnimateEntry}
          showMoreLabel={showMoreLabel}
          showLessLabel={showLessLabel}
          onToggleExpand={toggleExpand}
          onOpenLinkedContext={onOpenLinkedContext}
          onProactiveActionResolved={onProactiveActionResolved}
          onReloadConversation={onReloadConversation}
        />
      );
    },
    [
      accountScope,
      activePulse.pulse_id,
      client,
      expandedIds,
      locale,
      offline,
      onOpenLinkedContext,
      onProactiveActionResolved,
      onReloadConversation,
      resolveMessageTimestamp,
      showLessLabel,
      showMoreLabel,
      t,
      toggleExpand,
    ],
  );

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
      keyboardVerticalOffset={hideHeader ? insets.top + HEADER_CONTENT_HEIGHT : 0}
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      {/* Floating Dot-Inspired Top Header (hidden when hosted under UnifiedPulseHeader) */}
      {!hideHeader ? (
        <View
          style={[
            styles.header,
            {
              paddingTop: Math.max(insets.top + 8, 16),
            },
          ]}
        >
          <Pressable
            testID="chat-menu-button"
            accessibilityRole="button"
            accessibilityLabel={t('chat.openMenu')}
            onPress={() => {
              Keyboard.dismiss?.();
              setDrawerOpen(true);
            }}
            style={[
              styles.circleButton,
              {
                backgroundColor: tokens.colors.glassTint,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <PulseIcon name="menu" size={18} color={tokens.colors.textPrimary} />
          </Pressable>

          <View style={styles.headerCenter}>
            <PulseAvatarSkia
              family={activePulse.mascot_family}
              preset={activePulse.mascot_preset}
              mascotConfig={activePulse.mascot_config}
              state={
                isStreaming && Boolean(streamingReply?.trim())
                  ? 'speaking'
                  : isTyping || isStreaming
                    ? 'reflecting'
                    : activePulse.status === 'paused'
                      ? 'paused'
                      : 'idle'
              }
              size={54}
              name={activePulse.display_name}
            />
            <LiquidGlassCard
              testID="chat-pulse-name-pill"
              radius={tokens.radii.pill}
              style={styles.namePill}
              contentStyle={styles.namePillContent}
            >
              <Text
                numberOfLines={1}
                style={[
                  styles.namePillText,
                  {
                    color: tokens.colors.textPrimary,
                    fontSize: tokens.typography.size.xs,
                  },
                ]}
              >
                {activePulse.display_name}
              </Text>
            </LiquidGlassCard>
          </View>

          <Pressable
            testID="chat-voice-call-button"
            accessibilityRole="button"
            accessibilityLabel={t('chat.startVoice')}
            onPress={onOpenVoice}
            style={[
              styles.circleButton,
              {
                backgroundColor: tokens.colors.glassTint,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <PulseIcon name="mic" size={18} color={tokens.colors.textPrimary} />
          </Pressable>
        </View>
      ) : null}

      {/* Message Thread */}
      <FlatList
        ref={listRef}
        testID="chat-message-list"
        data={visibleMessages}
        extraData={expandedIds}
        keyExtractor={keyExtractor}
        renderItem={renderMessageItem}
        contentContainerStyle={styles.threadContent}
        initialNumToRender={30}
        maxToRenderPerBatch={20}
        windowSize={11}
        keyboardShouldPersistTaps="handled"
        onScroll={handleListScroll}
        scrollEventThrottle={32}
        ListEmptyComponent={
          <View style={styles.emptyState}>
            <Text
              style={[
                styles.emptyTitle,
                {
                  color: tokens.colors.textPrimary,
                  fontSize: tokens.typography.size.xl,
                },
              ]}
            >
              {t('chat.emptyTitle', { name: activePulse.display_name })}
            </Text>
            <Text
              style={[
                styles.emptySubtitle,
                {
                  color: tokens.colors.textSecondary,
                  fontSize: tokens.typography.size.sm,
                },
              ]}
            >
              {t('chat.emptySubtitle')}
            </Text>
          </View>
        }
        ListFooterComponent={
          isTyping || isStreaming ? (
            <View testID="chat-live-activity-footer" style={styles.liveActivityFooter}>
              {liveSteps.length > 0 ? (
                <View style={styles.liveStepsList}>
                  {liveSteps.map((step) => (
                    <View
                      key={step.id}
                      testID="chat-live-step-chip"
                      style={[
                        styles.liveStepPill,
                        {
                          backgroundColor: tokens.colors.surfaceSubtle,
                          borderColor: step.active ? tokens.colors.accent : tokens.colors.divider,
                        },
                      ]}
                    >
                      <View
                        style={[
                          styles.liveStepDot,
                          {
                            backgroundColor: step.active
                              ? tokens.colors.accent
                              : tokens.colors.textMuted,
                          },
                        ]}
                      />
                      <Text
                        numberOfLines={1}
                        style={{
                          color: step.active ? tokens.colors.textPrimary : tokens.colors.textSecondary,
                          fontSize: 12,
                          flexShrink: 1,
                        }}
                      >
                        {step.label}
                      </Text>
                    </View>
                  ))}
                </View>
              ) : null}
              <PulseThinkingWave
                label={liveActivityLabel || t('chat.typing', { name: activePulse.display_name })}
                accentColor={tokens.colors.accent}
                textColor={tokens.colors.textMuted}
              />
            </View>
          ) : null
        }
      />

      {showJumpToBottom ? (
        <View
          pointerEvents="box-none"
          style={[
            styles.jumpToBottomWrap,
            {
              bottom:
                composerHeight +
                (dockVisible ? DOCK_HEIGHT + Math.max(insets.bottom, 12) + 12 : 16),
            },
          ]}
        >
          <Pressable
            testID="chat-scroll-to-bottom"
            accessibilityRole="button"
            accessibilityLabel={t('chat.scrollToBottom')}
            hitSlop={6}
            onPress={() => {
              updateJumpToBottom(false);
              scrollToBottomNow(true);
            }}
            style={[
              styles.jumpToBottomBtn,
              {
                backgroundColor: tokens.colors.accent,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <PulseIcon name="arrowDown" size={18} color={tokens.colors.accentContrast} />
          </Pressable>
        </View>
      ) : null}

      {sendError ? (
        <View style={styles.sendErrorBar}>
          <Text testID="chat-send-error" style={{ color: tokens.colors.danger, fontSize: 12 }}>
            {sendError}
          </Text>
        </View>
      ) : null}

      {pendingAttachments.length > 0 ? (
        <ScrollView
          horizontal
          showsHorizontalScrollIndicator={false}
          testID="chat-pending-attachments"
          style={styles.attachmentStrip}
          contentContainerStyle={styles.attachmentStripContent}
        >
          {pendingAttachments.map((att) => (
            <View
              key={att.id}
              testID={`chat-attachment-chip-${att.id}`}
              style={[
                styles.attachmentChip,
                {
                  backgroundColor: tokens.colors.glassTint,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            >
              <Text
                numberOfLines={1}
                style={[styles.attachmentChipText, { color: tokens.colors.textPrimary }]}
              >
                {att.name}
              </Text>
              <Pressable
                testID={`chat-remove-attachment-${att.id}`}
                accessibilityRole="button"
                accessibilityLabel={t('chat.removeAttachment')}
                onPress={() => handleRemoveAttachment(att.id)}
                hitSlop={8}
                style={styles.attachmentRemoveBtn}
              >
                <Text style={{ color: tokens.colors.textSecondary, fontSize: 13, fontWeight: '700' }}>
                  ×
                </Text>
              </Pressable>
            </View>
          ))}
        </ScrollView>
      ) : null}

      {/* Floating Pill Composer */}
      <View
        onLayout={(ev) => {
          const h = ev.nativeEvent.layout.height;
          if (h > 0 && Math.abs(h - composerHeight) > 2) {
            setComposerHeight(h);
          }
        }}
        style={[
          styles.composerOuter,
          {
            paddingBottom: dockVisible
              ? DOCK_HEIGHT + Math.max(insets.bottom, 12) + 8
              : Math.max(insets.bottom, 10),
          },
        ]}
      >
        <LiquidGlassCard
          testID="chat-composer-pill"
          radius={tokens.radii.pill}
          contentStyle={styles.composerContent}
        >
          <Pressable
            testID="chat-attach-button"
            accessibilityRole="button"
            accessibilityLabel={t('chat.attachFile')}
            onPress={() => {
              Keyboard.dismiss?.();
              setAttachOpen(true);
            }}
            style={[styles.composerCircle, { backgroundColor: tokens.colors.surfaceSubtle }]}
          >
            <PulseIcon name="plus" size={18} color={tokens.colors.textPrimary} />
          </Pressable>

          <TextInput
            testID="chat-message-input"
            value={draft}
            onChangeText={setDraft}
            placeholder={
              uploadingAttachments
                ? t('chat.uploadingAttachments')
                : t('chat.inputPlaceholder', { name: activePulse.display_name })
            }
            placeholderTextColor={tokens.colors.textMuted}
            multiline
            style={[
              styles.composerInput,
              {
                color: tokens.colors.textPrimary,
                fontSize: tokens.typography.size.md,
              },
            ]}
          />

          {hasText || pendingAttachments.length > 0 ? (
            <Pressable
              testID="chat-send-button"
              accessibilityRole="button"
              accessibilityLabel={t('chat.send')}
              disabled={!canSend}
              onPress={() => void handleSend()}
              style={[styles.composerCircle, { backgroundColor: tokens.colors.accent }]}
            >
              <PulseIcon name="send" size={17} color={tokens.colors.accentContrast} />
            </Pressable>
          ) : (
            <Pressable
              testID="chat-mic-button"
              accessibilityRole="button"
              accessibilityLabel={t('chat.voiceDictation')}
              onPress={onOpenVoice}
              style={[styles.composerCircle, { backgroundColor: tokens.colors.surfaceSubtle }]}
            >
              <PulseIcon name="mic" size={18} color={tokens.colors.textPrimary} />
            </Pressable>
          )}
        </LiquidGlassCard>
      </View>

      {/* Quick Pulse & Account Drawer — in-tree overlay View (no native Android Modal over Skia) */}
      {drawerOpen ? (
        <View style={styles.modalRoot} testID="chat-pulse-drawer-overlay">
          <Pressable
            style={styles.modalBackdropOverlay}
            onPress={() => setDrawerOpen(false)}
            accessibilityRole="button"
            accessibilityLabel={t('common.close')}
          />
          <LiquidGlassCard
            testID="chat-pulse-drawer"
            radius={tokens.radii.sheet}
            useShader={false}
            elevated
            style={styles.sheetCard}
            contentStyle={styles.sheetContent}
          >
            <View style={styles.sheetHandle} />
            <Text style={[styles.sheetTitle, { color: tokens.colors.textPrimary }]}>
              {t('chat.drawerTitle')}
            </Text>
            <ScrollView style={styles.drawerScroll} showsVerticalScrollIndicator={false}>
              {(pulses.length > 0 ? pulses : [activePulse]).map((pulse) => {
                const isActive = pulse.pulse_id === activePulse.pulse_id;
                return (
                  <Pressable
                    key={pulse.pulse_id}
                    testID={`chat-drawer-pulse-${pulse.pulse_id}`}
                    onPress={() => {
                      setDrawerOpen(false);
                      onSelectPulse?.(pulse.pulse_id);
                    }}
                    style={[
                      styles.drawerItem,
                      {
                        backgroundColor: isActive
                          ? tokens.colors.accentSoft
                          : 'transparent',
                        borderColor: isActive
                          ? tokens.colors.accent
                          : tokens.colors.divider,
                      },
                    ]}
                  >
                    <PulseDotBadge pulse={pulse} size={34} />
                    <View style={styles.drawerTextWrap}>
                      <Text
                        style={{
                          color: tokens.colors.textPrimary,
                          fontWeight: '600',
                          fontSize: 15,
                        }}
                      >
                        {pulse.display_name}
                      </Text>
                      {pulse.role_summary ? (
                        <Text
                          numberOfLines={1}
                          style={{ color: tokens.colors.textSecondary, fontSize: 12 }}
                        >
                          {pulse.role_summary}
                        </Text>
                      ) : null}
                    </View>
                    {isActive ? (
                      <View
                        style={[
                          styles.activeIndicatorDot,
                          { backgroundColor: tokens.colors.accent },
                        ]}
                      />
                    ) : null}
                  </Pressable>
                );
              })}
            </ScrollView>

            {onOpenHub ? (
              <Pressable
                testID="chat-drawer-open-hub"
                onPress={() => {
                  setDrawerOpen(false);
                  onOpenHub();
                }}
                style={[styles.drawerHubBtn, { borderColor: tokens.colors.glassBorder }]}
              >
                <Text style={{ color: tokens.colors.accent, fontWeight: '600', fontSize: 14 }}>
                  {t('chat.openHub')}
                </Text>
              </Pressable>
            ) : null}
          </LiquidGlassCard>
        </View>
      ) : null}

      {/* Attachment Sheet — in-tree overlay View (zero Android Modal freeze over Skia/keyboard) */}
      {attachOpen ? (
        <View style={styles.modalRoot} testID="chat-attach-sheet-overlay">
          <Pressable
            style={styles.modalBackdropOverlay}
            onPress={() => setAttachOpen(false)}
            accessibilityRole="button"
            accessibilityLabel={t('common.close')}
          />
          <LiquidGlassCard
            testID="chat-attach-sheet"
            radius={tokens.radii.sheet}
            useShader={false}
            elevated
            style={styles.sheetCard}
            contentStyle={styles.sheetContent}
          >
            <View style={styles.sheetHandle} />
            <Text style={[styles.sheetTitle, { color: tokens.colors.textPrimary }]}>
              {t('chat.attachmentsTitle')}
            </Text>
            {(['camera', 'gallery', 'document'] as const).map((source) => (
              <Pressable
                key={source}
                testID={`chat-attach-${source}`}
                onPress={() => void handlePickAttachment(source)}
                style={[
                  styles.drawerItem,
                  {
                    backgroundColor: 'transparent',
                    borderColor: tokens.colors.divider,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '500', fontSize: 15 }}>
                  {source === 'camera'
                    ? t('chat.cameraOption')
                    : source === 'gallery'
                      ? t('chat.galleryOption')
                      : t('chat.documentOption')}
                </Text>
              </Pressable>
            ))}
          </LiquidGlassCard>
        </View>
      ) : null}
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  header: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    paddingHorizontal: 18,
    paddingBottom: 10,
  },
  circleButton: {
    width: 44,
    height: 44,
    borderRadius: 22,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6,
  },
  menuLines: {
    gap: 4,
    alignItems: 'center',
  },
  menuLine: {
    width: 16,
    height: 2,
    borderRadius: 1,
  },
  headerCenter: {
    alignItems: 'center',
    gap: 4,
  },
  namePill: {
    marginTop: -4,
  },
  namePillContent: {
    paddingHorizontal: 14,
    paddingVertical: 4,
  },
  namePillText: {
    fontWeight: '600',
  },
  voiceGlyph: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
  },
  voiceBarShort: {
    width: 3,
    height: 9,
    borderRadius: 2,
  },
  voiceBarTall: {
    width: 3,
    height: 16,
    borderRadius: 2,
  },
  threadContent: {
    paddingHorizontal: 16,
    paddingTop: 8,
    paddingBottom: 18,
    flexGrow: 1,
  },
  messageGroup: {
    marginBottom: 12,
  },
  dividerRow: {
    alignItems: 'center',
    marginVertical: 12,
  },
  dividerText: {
    fontWeight: '500',
  },
  bubbleRow: {
    flexDirection: 'row',
  },
  bubbleRowUser: {
    justifyContent: 'flex-end',
  },
  bubbleRowPulse: {
    justifyContent: 'flex-start',
  },
  bubbleUser: {
    maxWidth: '82%',
    paddingHorizontal: 16,
    paddingVertical: 11,
    borderWidth: 1,
  },
  bubblePulseEditorial: {
    maxWidth: '94%',
    paddingVertical: 6,
    paddingLeft: 10,
    paddingRight: 4,
    borderLeftWidth: 2,
  },
  bubbleText: {
    fontWeight: '400',
  },
  showMoreButton: {
    marginTop: 8,
    alignSelf: 'flex-start',
  },
  showMoreText: {
    fontSize: 13,
    fontWeight: '600',
  },
  emptyState: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingVertical: 64,
    paddingHorizontal: 28,
    gap: 8,
  },
  emptyTitle: {
    fontWeight: '600',
    textAlign: 'center',
  },
  emptySubtitle: {
    textAlign: 'center',
    lineHeight: 21,
  },
  typingRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    paddingHorizontal: 10,
    paddingVertical: 10,
  },
  typingDotsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
  },
  typingDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  jumpToBottomWrap: {
    position: 'absolute',
    left: 0,
    right: 0,
    alignItems: 'center',
    zIndex: 15,
  },
  jumpToBottomBtn: {
    width: 38,
    height: 38,
    borderRadius: 19,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  dotBadgeOuter: {
    borderWidth: 1.2,
    alignItems: 'center',
    justifyContent: 'center',
    position: 'relative',
  },
  dotBadgeHighlight: {
    position: 'absolute',
    backgroundColor: 'rgba(255, 255, 255, 0.55)',
  },
  dotBadgeEyes: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    marginTop: 2,
  },
  dotBadgeEye: {
    width: 3.5,
    height: 3.5,
    borderRadius: 2,
  },
  activeIndicatorDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  sendErrorBar: {
    paddingHorizontal: 20,
    paddingBottom: 6,
  },
  composerOuter: {
    paddingHorizontal: 14,
    paddingBottom: 8,
  },
  composerContent: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 8,
    paddingVertical: 6,
    gap: 8,
  },
  composerCircle: {
    width: 38,
    height: 38,
    borderRadius: 19,
    alignItems: 'center',
    justifyContent: 'center',
  },
  plusSymbol: {
    fontSize: 20,
    fontWeight: '500',
    lineHeight: 22,
  },
  sendArrow: {
    fontSize: 17,
    fontWeight: '700',
  },
  composerInput: {
    flex: 1,
    maxHeight: 110,
    paddingVertical: 6,
    paddingHorizontal: 4,
  },
  micGlyph: {
    alignItems: 'center',
    justifyContent: 'center',
    gap: 2,
  },
  micHead: {
    width: 8,
    height: 12,
    borderRadius: 4,
  },
  micStem: {
    width: 10,
    height: 2,
    borderRadius: 1,
  },
  modalRoot: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 80,
    elevation: 28,
    justifyContent: 'flex-end',
    padding: 16,
  },
  liveActivityFooter: {
    gap: 6,
    paddingBottom: 8,
  },
  liveStepsList: {
    gap: 4,
    paddingHorizontal: 14,
  },
  liveStepPill: {
    flexDirection: 'row',
    alignItems: 'center',
    alignSelf: 'flex-start',
    maxWidth: '92%',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 12,
    borderWidth: 1,
    gap: 7,
  },
  liveStepDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  attachmentStrip: {
    maxHeight: 44,
    marginBottom: 4,
  },
  attachmentStripContent: {
    paddingHorizontal: 16,
    gap: 8,
    alignItems: 'center',
  },
  attachmentChip: {
    flexDirection: 'row',
    alignItems: 'center',
    borderWidth: 1,
    borderRadius: 999,
    paddingLeft: 12,
    paddingRight: 8,
    paddingVertical: 5,
    gap: 6,
    maxWidth: 200,
  },
  attachmentChipText: {
    fontSize: 12,
    fontWeight: '600',
    flexShrink: 1,
  },
  attachmentRemoveBtn: {
    paddingHorizontal: 2,
  },
  modalBackdropOverlay: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: 'rgba(0, 0, 0, 0.48)',
  },
  sheetCard: {
    width: '100%',
  },
  sheetContent: {
    padding: 18,
    gap: 10,
  },
  sheetHandle: {
    width: 36,
    height: 4,
    borderRadius: 2,
    backgroundColor: 'rgba(255, 255, 255, 0.22)',
    alignSelf: 'center',
    marginBottom: 4,
  },
  drawerScroll: {
    maxHeight: 320,
  },
  sheetTitle: {
    fontSize: 16,
    fontWeight: '700',
    marginBottom: 4,
  },
  drawerItem: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 11,
    paddingHorizontal: 12,
    borderRadius: 16,
    borderWidth: 1,
    gap: 12,
    marginBottom: 8,
  },
  drawerTextWrap: {
    flex: 1,
  },
  drawerHubBtn: {
    marginTop: 6,
    paddingVertical: 12,
    borderRadius: 999,
    borderWidth: 1,
    alignItems: 'center',
  },
});
