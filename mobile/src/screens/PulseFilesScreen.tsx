import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Image,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import {
  OrinApiError,
  type PulseInstance,
  type PulseLibraryItem,
  type PulseLibraryTab,
  type PulseLibraryTextPreview,
} from '../api/types';
import { DOCK_HEIGHT } from '../components/FloatingBottomDock';
import { InTreeSheetOverlay } from '../components/InTreeSheetOverlay';
import { MarkdownText } from '../components/MarkdownText';
import { PulseIcon, type PulseIconName } from '../components/PulseIcon';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import {
  pickAttachmentFromSource,
  type AttachmentSource,
  type PendingAttachment,
} from '../utils/attachments';

export interface PulseFilesScreenProps {
  readonly activePulse: PulseInstance;
  readonly conversationId: string | null;
  readonly filesItems: readonly PulseLibraryItem[];
  readonly mediaItems: readonly PulseLibraryItem[];
  readonly activeSubTab: PulseLibraryTab;
  readonly onChangeSubTab: (tab: PulseLibraryTab) => void;
  readonly client: OrinMobileClient | null;
  readonly accountScope?: string;
  readonly loading?: boolean;
  readonly refreshing?: boolean;
  readonly errorMessage?: string | null;
  readonly uploadSignal?: number;
  readonly onRefresh?: () => void;
  readonly onLibraryUpdated?: () => void;
  readonly onSendToChat: (promptText: string, attachment?: PendingAttachment) => void;
}

function inferMimeTypeFromName(name: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.gif')) return 'image/gif';
  if (lower.endsWith('.mp4')) return 'video/mp4';
  if (lower.endsWith('.mov')) return 'video/quicktime';
  if (lower.endsWith('.mp3')) return 'audio/mpeg';
  if (lower.endsWith('.wav')) return 'audio/wav';
  if (lower.endsWith('.m4a')) return 'audio/mp4';
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.md')) return 'text/markdown';
  if (lower.endsWith('.txt')) return 'text/plain';
  if (lower.endsWith('.json')) return 'application/json';
  return 'application/octet-stream';
}

function formatBytes(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function resolveFileBadge(item: PulseLibraryItem, spaceLabel: string): string {
  if (item.kind === 'space') return spaceLabel;
  if (item.extension && item.extension.trim()) {
    return item.extension.replace(/^\./, '').toUpperCase().slice(0, 5);
  }
  const dotIdx = item.name.lastIndexOf('.');
  if (dotIdx !== -1 && dotIdx < item.name.length - 1) {
    return item.name.slice(dotIdx + 1).toUpperCase().slice(0, 5);
  }
  return 'FILE';
}

function resolveItemIcon(item: PulseLibraryItem): PulseIconName {
  switch (item.kind) {
    case 'space':
      return 'folder';
    case 'image':
      return 'image';
    case 'audio':
      return 'audio';
    case 'video':
      return 'video';
    default:
      return 'document';
  }
}

interface AuthenticatedMediaTileProps {
  readonly item: PulseLibraryItem;
  readonly pulseId: string;
  readonly client: OrinMobileClient | null;
  readonly accountScope?: string;
  readonly onPress: (item: PulseLibraryItem, cachedUri: string | null) => void;
}

function AuthenticatedMediaTile({
  item,
  pulseId,
  client,
  accountScope,
  onPress,
}: AuthenticatedMediaTileProps): React.ReactElement {
  const { tokens } = useTheme();
  const [localUri, setLocalUri] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let active = true;
    if (item.kind !== 'image' || !client || !item.item_id.startsWith('att_')) {
      return undefined;
    }
    void client
      .downloadLibraryFileToCache(pulseId, item.item_id, item.name, { accountScope })
      .then((res) => {
        if (active && res?.uri) {
          setLocalUri(res.uri);
        }
      })
      .catch(() => {
        if (active) setLoadFailed(true);
      });
    return () => {
      active = false;
    };
  }, [accountScope, client, item.item_id, item.kind, item.name, pulseId]);

  return (
    <Pressable
      testID={`media-tile-${item.item_id}`}
      accessibilityRole="button"
      accessibilityLabel={item.name}
      onPress={() => onPress(item, localUri)}
      style={[
        styles.mediaTile,
        {
          backgroundColor: tokens.colors.surface,
          borderColor: tokens.colors.glassBorder,
        },
      ]}
    >
      {item.kind === 'image' && localUri && !loadFailed ? (
        <Image
          testID={`media-thumb-${item.item_id}`}
          source={{ uri: localUri }}
          resizeMode="cover"
          style={styles.mediaThumb}
        />
      ) : (
        <View style={styles.mediaPlaceholder}>
          <PulseIcon name={resolveItemIcon(item)} size={24} color={tokens.colors.accent} />
          <Text
            numberOfLines={1}
            style={[styles.mediaCaption, { color: tokens.colors.textSecondary }]}
          >
            {item.name}
          </Text>
        </View>
      )}
    </Pressable>
  );
}

export function PulseFilesScreen({
  activePulse,
  conversationId,
  filesItems,
  mediaItems,
  activeSubTab,
  onChangeSubTab,
  client,
  accountScope,
  loading = false,
  refreshing = false,
  errorMessage = null,
  uploadSignal = 0,
  onRefresh,
  onLibraryUpdated,
  onSendToChat,
}: PulseFilesScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const [menuItem, setMenuItem] = useState<PulseLibraryItem | null>(null);
  const [textPreview, setTextPreview] = useState<PulseLibraryTextPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [mediaPreview, setMediaPreview] = useState<{
    item: PulseLibraryItem;
    localUri: string | null;
  } | null>(null);
  const [uploadSheetOpen, setUploadSheetOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [preparingChatItemId, setPreparingChatItemId] = useState<string | null>(null);
  const [toastMessage, setToastMessage] = useState<string | null>(null);

  useEffect(() => {
    if (uploadSignal > 0) {
      setUploadSheetOpen(true);
    }
  }, [uploadSignal]);

  const handleOpenTextPreview = useCallback(
    async (item: PulseLibraryItem) => {
      if (!client || item.kind === 'space') return;
      setMenuItem(null);
      setPreviewError(null);
      setTextPreview(null);
      setPreviewLoading(true);
      try {
        const preview = await client.fetchLibraryTextPreview(activePulse.pulse_id, item.item_id);
        setTextPreview(preview);
      } catch (error) {
        if (error instanceof OrinApiError && error.status === 413) {
          setPreviewError(t('files.previewTooLarge'));
        } else {
          setPreviewError(t('files.previewFailed'));
        }
      } finally {
        setPreviewLoading(false);
      }
    },
    [activePulse.pulse_id, client, t],
  );

  const handleDownloadFile = useCallback(
    async (item: PulseLibraryItem) => {
      if (!client || item.kind === 'space') return;
      setMenuItem(null);
      setToastMessage(null);
      try {
        await client.downloadLibraryFileToCache(activePulse.pulse_id, item.item_id, item.name, {
          accountScope,
          download: true,
        });
        setToastMessage(t('files.downloadedToCache', { name: item.name }));
      } catch (error) {
        if (error instanceof OrinApiError && error.status === 413) {
          setToastMessage(t('files.downloadTooLarge'));
        } else {
          setToastMessage(t('files.downloadFailed'));
        }
      }
    },
    [accountScope, activePulse.pulse_id, client, t],
  );

  const handleSendItemToChat = useCallback(
    async (item: PulseLibraryItem) => {
      if (item.kind === 'space') {
        setMenuItem(null);
        setMediaPreview(null);
        onSendToChat(t('files.sendSpaceToChatSeed', { name: item.name }));
        return;
      }
      if (preparingChatItemId) return;
      if (!client) {
        setMenuItem(null);
        setMediaPreview(null);
        setToastMessage(t('files.sendToChatFailed'));
        return;
      }
      setPreparingChatItemId(item.item_id);
      setToastMessage(null);
      try {
        const downloaded = await client.downloadLibraryFileToCache(
          activePulse.pulse_id,
          item.item_id,
          item.name,
          { accountScope },
        );
        if (!downloaded?.uri) {
          throw new Error('empty_download_uri');
        }
        const attachment: PendingAttachment = {
          id: `lib-${item.item_id}-${Date.now()}`,
          uri: downloaded.uri,
          name: item.name,
          mimeType: item.media_type?.trim() || inferMimeTypeFromName(item.name),
          ...(typeof item.bytes === 'number' ? { sizeBytes: item.bytes } : {}),
        };
        setMenuItem(null);
        setMediaPreview(null);
        onSendToChat('', attachment);
      } catch (error) {
        setMenuItem(null);
        setMediaPreview(null);
        if (error instanceof OrinApiError && error.status === 413) {
          setToastMessage(t('files.downloadTooLarge'));
        } else {
          setToastMessage(t('files.sendToChatFailed'));
        }
      } finally {
        setPreparingChatItemId(null);
      }
    },
    [accountScope, activePulse.pulse_id, client, onSendToChat, preparingChatItemId, t],
  );

  const handlePickAndUpload = async (source: AttachmentSource) => {
    setUploadSheetOpen(false);
    if (!client) return;
    setToastMessage(null);
    const result = await pickAttachmentFromSource(source);
    if (result.status === 'permission_denied') {
      setToastMessage(
        source === 'camera'
          ? t('chat.attachCameraPermissionDenied')
          : t('chat.attachGalleryPermissionDenied'),
      );
      return;
    }
    if (result.status !== 'picked' || result.items.length === 0) {
      return;
    }

    setUploading(true);
    try {
      let targetConversationId = conversationId;
      if (!targetConversationId) {
        const ensured = await client.ensurePulseConversation(activePulse.pulse_id);
        targetConversationId = ensured.conversation_id;
      }

      const uploadedIds: string[] = [];
      for (const att of result.items) {
        const uploaded = await client.uploadFile({
          uri: att.uri,
          name: att.name,
          mimeType: att.mimeType,
        });
        uploadedIds.push(uploaded.upload_id);
      }

      if (targetConversationId && uploadedIds.length > 0) {
        // Immediately promote staged upload into the active Pulse conversation (P0-2)
        await client.sendPulseMessage(targetConversationId, {
          message: '',
          attachments: uploadedIds,
        });
      }
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(
        () => undefined,
      );
      setToastMessage(t('files.uploadPromoted'));
      onLibraryUpdated?.();
    } catch {
      setToastMessage(t('files.uploadFailed'));
    } finally {
      setUploading(false);
    }
  };

  const listBottomPadding = DOCK_HEIGHT + Math.max(insets.bottom, 12) + 28;
  const activeData = activeSubTab === 'files' ? filesItems : mediaItems;

  return (
    <View style={[styles.screen, { backgroundColor: tokens.colors.background }]}>
      <View style={styles.topControls}>
        {/* Muse Print 5 Segmented Pill Control: Arquivos | Mídia */}
        <View
          testID="files-segmented-control"
          style={[
            styles.segmentedPill,
            {
              backgroundColor: tokens.colors.surface,
              borderColor: tokens.colors.glassBorder,
            },
          ]}
        >
          <Pressable
            testID="files-segment-files"
            accessibilityRole="tab"
            accessibilityState={{ selected: activeSubTab === 'files' }}
            accessibilityLabel={t('files.tabFiles')}
            onPress={() => onChangeSubTab('files')}
            style={[
              styles.segmentBtn,
              activeSubTab === 'files'
                ? { backgroundColor: tokens.colors.accentSoft }
                : null,
            ]}
          >
            <Text
              style={[
                styles.segmentText,
                {
                  color:
                    activeSubTab === 'files'
                      ? tokens.colors.accent
                      : tokens.colors.textSecondary,
                },
              ]}
            >
              {t('files.tabFiles')}
            </Text>
          </Pressable>

          <Pressable
            testID="files-segment-media"
            accessibilityRole="tab"
            accessibilityState={{ selected: activeSubTab === 'media' }}
            accessibilityLabel={t('files.tabMedia')}
            onPress={() => onChangeSubTab('media')}
            style={[
              styles.segmentBtn,
              activeSubTab === 'media'
                ? { backgroundColor: tokens.colors.accentSoft }
                : null,
            ]}
          >
            <Text
              style={[
                styles.segmentText,
                {
                  color:
                    activeSubTab === 'media'
                      ? tokens.colors.accent
                      : tokens.colors.textSecondary,
                },
              ]}
            >
              {t('files.tabMedia')}
            </Text>
          </Pressable>
        </View>

        {uploading ? (
          <View testID="files-uploading-banner" style={styles.uploadingRow}>
            <ActivityIndicator size="small" color={tokens.colors.accent} />
            <Text style={[styles.toastText, { color: tokens.colors.textSecondary }]}>
              {t('chat.uploadingAttachments')}
            </Text>
          </View>
        ) : null}

        {errorMessage ? (
          <View
            testID="files-error-banner"
            style={[
              styles.errorBanner,
              {
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.danger,
              },
            ]}
          >
            <Text style={[styles.errorText, { color: tokens.colors.danger }]}>
              {errorMessage}
            </Text>
            {onRefresh ? (
              <Pressable
                testID="files-retry-button"
                accessibilityRole="button"
                onPress={onRefresh}
                style={styles.retryBtn}
              >
                <Text style={[styles.retryText, { color: tokens.colors.accent }]}>
                  {t('common.retry')}
                </Text>
              </Pressable>
            ) : null}
          </View>
        ) : null}

        {toastMessage ? (
          <Text
            testID="files-toast"
            style={[styles.toastText, { color: tokens.colors.textSecondary }]}
          >
            {toastMessage}
          </Text>
        ) : null}
      </View>

      {activeSubTab === 'files' ? (
        <FlatList
          key="files-list"
          testID="pulse-files-list"
          data={filesItems}
          keyExtractor={(item) => item.item_id}
          initialNumToRender={12}
          maxToRenderPerBatch={10}
          windowSize={7}
          removeClippedSubviews={Platform.OS === 'android'}
          refreshing={refreshing}
          onRefresh={onRefresh}
          contentContainerStyle={[
            styles.listContent,
            { paddingBottom: listBottomPadding },
          ]}
          renderItem={({ item }) => {
            const badge = resolveFileBadge(item, t('files.spaceBadge'));
            const sizeText = formatBytes(item.bytes);
            const subtitle =
              item.kind === 'space'
                ? item.subtitle || t('files.spaceSubtitle')
                : [item.subtitle, sizeText].filter(Boolean).join(' · ') || item.media_type || '';

            return (
              <Pressable
                testID={`file-row-${item.item_id}`}
                accessibilityRole="button"
                accessibilityLabel={item.name}
                onPress={() => {
                  if (item.kind !== 'space' && item.previewable) {
                    void handleOpenTextPreview(item);
                  } else {
                    setMenuItem(item);
                  }
                }}
                style={[styles.fileRow, { borderBottomColor: tokens.colors.divider }]}
              >
                <View
                  style={[
                    styles.extBadge,
                    {
                      backgroundColor:
                        item.kind === 'space'
                          ? tokens.colors.accentSoft
                          : tokens.colors.surfaceSubtle,
                    },
                  ]}
                >
                  <PulseIcon
                    name={resolveItemIcon(item)}
                    size={16}
                    color={
                      item.kind === 'space'
                        ? tokens.colors.accent
                        : tokens.colors.textPrimary
                    }
                  />
                  <Text
                    numberOfLines={1}
                    style={[
                      styles.extBadgeText,
                      {
                        color:
                          item.kind === 'space'
                            ? tokens.colors.accent
                            : tokens.colors.textSecondary,
                      },
                    ]}
                  >
                    {badge}
                  </Text>
                </View>

                <View style={styles.fileTextCol}>
                  <Text
                    numberOfLines={1}
                    maxFontSizeMultiplier={1.4}
                    style={[styles.fileName, { color: tokens.colors.textPrimary }]}
                  >
                    {item.name}
                  </Text>
                  {subtitle ? (
                    <Text
                      numberOfLines={1}
                      maxFontSizeMultiplier={1.4}
                      style={[styles.fileSubtitle, { color: tokens.colors.textMuted }]}
                    >
                      {subtitle}
                    </Text>
                  ) : null}
                </View>

                <Pressable
                  testID={`file-menu-${item.item_id}`}
                  accessibilityRole="button"
                  accessibilityLabel={t('files.fileActionsFor', { name: item.name })}
                  onPress={() => setMenuItem(item)}
                  style={styles.menuHitbox}
                >
                  <PulseIcon name="more" size={18} color={tokens.colors.textSecondary} />
                </Pressable>
              </Pressable>
            );
          }}
          ListEmptyComponent={
            loading ? (
              <View style={styles.emptyWrap}>
                <ActivityIndicator size="small" color={tokens.colors.accent} />
              </View>
            ) : (
              <View testID="files-empty-state" style={styles.emptyWrap}>
                <View style={[styles.emptyIconCircle, { backgroundColor: tokens.colors.surface }]}>
                  <PulseIcon name="files" size={26} color={tokens.colors.accent} />
                </View>
                <Text style={[styles.emptyTitle, { color: tokens.colors.textPrimary }]}>
                  {t('files.emptyFilesTitle')}
                </Text>
                <Text style={[styles.emptySubtitle, { color: tokens.colors.textSecondary }]}>
                  {t('files.emptyFilesSubtitle')}
                </Text>
                <Pressable
                  testID="files-empty-upload-cta"
                  accessibilityRole="button"
                  onPress={() => setUploadSheetOpen(true)}
                  style={[styles.emptyCta, { backgroundColor: tokens.colors.accent }]}
                >
                  <Text style={[styles.emptyCtaText, { color: tokens.colors.accentContrast }]}>
                    {t('files.uploadAction')}
                  </Text>
                </Pressable>
              </View>
            )
          }
        />
      ) : (
        <FlatList
          key="media-grid"
          testID="pulse-media-grid"
          data={activeData}
          numColumns={3}
          keyExtractor={(item) => item.item_id}
          initialNumToRender={12}
          maxToRenderPerBatch={10}
          windowSize={7}
          removeClippedSubviews={Platform.OS === 'android'}
          refreshing={refreshing}
          onRefresh={onRefresh}
          columnWrapperStyle={styles.mediaRow}
          contentContainerStyle={[
            styles.listContent,
            { paddingBottom: listBottomPadding },
          ]}
          renderItem={({ item }) => (
            <AuthenticatedMediaTile
              item={item}
              pulseId={activePulse.pulse_id}
              client={client}
              accountScope={accountScope}
              onPress={(clickedItem, cachedUri) =>
                setMediaPreview({ item: clickedItem, localUri: cachedUri })
              }
            />
          )}
          ListEmptyComponent={
            loading ? (
              <View style={styles.emptyWrap}>
                <ActivityIndicator size="small" color={tokens.colors.accent} />
              </View>
            ) : (
              <View testID="media-empty-state" style={styles.emptyWrap}>
                <View style={[styles.emptyIconCircle, { backgroundColor: tokens.colors.surface }]}>
                  <PulseIcon name="image" size={26} color={tokens.colors.accent} />
                </View>
                <Text style={[styles.emptyTitle, { color: tokens.colors.textPrimary }]}>
                  {t('files.emptyMediaTitle')}
                </Text>
                <Text style={[styles.emptySubtitle, { color: tokens.colors.textSecondary }]}>
                  {t('files.emptyMediaSubtitle')}
                </Text>
              </View>
            )
          }
        />
      )}

      {/* Context Menu for File or Space */}
      <InTreeSheetOverlay
        visible={Boolean(menuItem)}
        onClose={() => setMenuItem(null)}
        closeLabel={t('common.close')}
        testID="file-menu-sheet"
      >
        {menuItem ? (
          <View
            style={[
              styles.sheet,
              {
                backgroundColor: tokens.colors.backgroundElevated,
                borderTopColor: tokens.colors.glassBorder,
                paddingBottom: Math.max(insets.bottom, 16),
              },
            ]}
          >
            <View style={styles.handleRow}>
              <View style={[styles.handle, { backgroundColor: tokens.colors.divider }]} />
            </View>
            <Text
              numberOfLines={1}
              style={[styles.sheetTitle, { color: tokens.colors.textPrimary }]}
            >
              {menuItem.name}
            </Text>

            {menuItem.kind !== 'space' && menuItem.previewable ? (
              <Pressable
                testID="file-menu-preview"
                accessibilityRole="button"
                onPress={() => void handleOpenTextPreview(menuItem)}
                style={[styles.menuRow, { borderBottomColor: tokens.colors.divider }]}
              >
                <PulseIcon name="document" size={18} color={tokens.colors.accent} />
                <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
                  {t('files.menuPreview')}
                </Text>
              </Pressable>
            ) : null}

            <Pressable
              testID="file-menu-send-chat"
              accessibilityRole="button"
              disabled={Boolean(preparingChatItemId)}
              onPress={() => void handleSendItemToChat(menuItem)}
              style={[styles.menuRow, { borderBottomColor: tokens.colors.divider }]}
            >
              {preparingChatItemId === menuItem.item_id ? (
                <ActivityIndicator size="small" color={tokens.colors.accent} />
              ) : (
                <PulseIcon name="chat" size={18} color={tokens.colors.textPrimary} />
              )}
              <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
                {preparingChatItemId === menuItem.item_id
                  ? t('files.preparingForChat')
                  : menuItem.kind === 'space'
                    ? t('files.menuDiscussSpace')
                    : t('files.menuSendToChat')}
              </Text>
            </Pressable>

            {menuItem.kind !== 'space' ? (
              <Pressable
                testID="file-menu-download"
                accessibilityRole="button"
                onPress={() => void handleDownloadFile(menuItem)}
                style={styles.menuRow}
              >
                <PulseIcon name="arrowDown" size={18} color={tokens.colors.textPrimary} />
                <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
                  {t('files.menuDownload')}
                </Text>
              </Pressable>
            ) : null}
          </View>
        ) : null}
      </InTreeSheetOverlay>

      {/* Authenticated Text/Markdown Preview Overlay */}
      <InTreeSheetOverlay
        visible={previewLoading || Boolean(textPreview) || Boolean(previewError)}
        onClose={() => {
          setTextPreview(null);
          setPreviewError(null);
          setPreviewLoading(false);
        }}
        closeLabel={t('common.close')}
        testID="file-text-preview-overlay"
      >
        <View
          style={[
            styles.previewSheet,
            {
              backgroundColor: tokens.colors.backgroundElevated,
              borderTopColor: tokens.colors.glassBorder,
              paddingBottom: Math.max(insets.bottom, 18),
            },
          ]}
        >
          <View style={styles.previewHeader}>
            <Text
              numberOfLines={1}
              style={[styles.sheetTitle, { color: tokens.colors.textPrimary, flex: 1 }]}
            >
              {textPreview?.name ?? textPreview?.filename ?? t('files.menuPreview')}
            </Text>
            <Pressable
              testID="file-text-preview-close"
              accessibilityRole="button"
              accessibilityLabel={t('common.close')}
              onPress={() => {
                setTextPreview(null);
                setPreviewError(null);
              }}
              style={styles.menuHitbox}
            >
              <PulseIcon name="close" size={18} color={tokens.colors.textSecondary} />
            </Pressable>
          </View>

          {previewLoading ? (
            <View style={styles.previewStateBox}>
              <ActivityIndicator size="small" color={tokens.colors.accent} />
            </View>
          ) : previewError ? (
            <View style={styles.previewStateBox}>
              <Text testID="file-text-preview-error" style={{ color: tokens.colors.danger }}>
                {previewError}
              </Text>
            </View>
          ) : textPreview ? (
            <ScrollView style={styles.previewScroll} contentContainerStyle={styles.previewBody}>
              <MarkdownText
                content={textPreview.content}
                textColor={tokens.colors.textPrimary}
                fontSize={14}
                lineHeight={21}
              />
              {textPreview.truncated ? (
                <Text style={[styles.truncatedHint, { color: tokens.colors.textMuted }]}>
                  {t('files.previewTruncated')}
                </Text>
              ) : null}
            </ScrollView>
          ) : null}
        </View>
      </InTreeSheetOverlay>

      {/* Media Preview In-Tree Overlay */}
      <InTreeSheetOverlay
        visible={Boolean(mediaPreview)}
        onClose={() => setMediaPreview(null)}
        closeLabel={t('common.close')}
        testID="media-preview-overlay"
        align="center"
      >
        {mediaPreview ? (
          <View
            style={[
              styles.mediaModalCard,
              {
                backgroundColor: tokens.colors.backgroundElevated,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <View style={styles.previewHeader}>
              <Text
                numberOfLines={1}
                style={[styles.sheetTitle, { color: tokens.colors.textPrimary, flex: 1 }]}
              >
                {mediaPreview.item.name}
              </Text>
              <Pressable
                testID="media-preview-close"
                accessibilityRole="button"
                accessibilityLabel={t('common.close')}
                onPress={() => setMediaPreview(null)}
                style={styles.menuHitbox}
              >
                <PulseIcon name="close" size={18} color={tokens.colors.textSecondary} />
              </Pressable>
            </View>

            {mediaPreview.item.kind === 'image' && mediaPreview.localUri ? (
              <Image
                source={{ uri: mediaPreview.localUri }}
                resizeMode="contain"
                style={styles.mediaModalImage}
              />
            ) : (
              <View style={styles.mediaModalFallback}>
                <PulseIcon
                  name={resolveItemIcon(mediaPreview.item)}
                  size={36}
                  color={tokens.colors.accent}
                />
                <Text style={{ color: tokens.colors.textSecondary }}>
                  {mediaPreview.item.media_type || mediaPreview.item.name}
                </Text>
              </View>
            )}

            <View style={styles.mediaModalFooter}>
              <Pressable
                testID="media-preview-send-chat"
                accessibilityRole="button"
                disabled={Boolean(preparingChatItemId)}
                onPress={() => void handleSendItemToChat(mediaPreview.item)}
                style={[styles.emptyCta, { backgroundColor: tokens.colors.accent }]}
              >
                {preparingChatItemId === mediaPreview.item.item_id ? (
                  <View style={styles.uploadingRow}>
                    <ActivityIndicator size="small" color={tokens.colors.accentContrast} />
                    <Text style={[styles.emptyCtaText, { color: tokens.colors.accentContrast }]}>
                      {t('files.preparingForChat')}
                    </Text>
                  </View>
                ) : (
                  <Text style={[styles.emptyCtaText, { color: tokens.colors.accentContrast }]}>
                    {t('files.menuSendToChat')}
                  </Text>
                )}
              </Pressable>
            </View>
          </View>
        ) : null}
      </InTreeSheetOverlay>

      {/* Upload Source Sheet */}
      <InTreeSheetOverlay
        visible={uploadSheetOpen}
        onClose={() => setUploadSheetOpen(false)}
        closeLabel={t('common.close')}
        testID="files-upload-sheet"
      >
        <View
          style={[
            styles.sheet,
            {
              backgroundColor: tokens.colors.backgroundElevated,
              borderTopColor: tokens.colors.glassBorder,
              paddingBottom: Math.max(insets.bottom, 16),
            },
          ]}
        >
          <View style={styles.handleRow}>
            <View style={[styles.handle, { backgroundColor: tokens.colors.divider }]} />
          </View>
          <Text style={[styles.sheetTitle, { color: tokens.colors.textPrimary }]}>
            {t('files.uploadSheetTitle')}
          </Text>
          <Pressable
            testID="files-upload-document"
            accessibilityRole="button"
            onPress={() => void handlePickAndUpload('document')}
            style={[styles.menuRow, { borderBottomColor: tokens.colors.divider }]}
          >
            <PulseIcon name="document" size={18} color={tokens.colors.accent} />
            <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
              {t('chat.documentOption')}
            </Text>
          </Pressable>
          <Pressable
            testID="files-upload-gallery"
            accessibilityRole="button"
            onPress={() => void handlePickAndUpload('gallery')}
            style={[styles.menuRow, { borderBottomColor: tokens.colors.divider }]}
          >
            <PulseIcon name="image" size={18} color={tokens.colors.accent} />
            <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
              {t('chat.galleryOption')}
            </Text>
          </Pressable>
          <Pressable
            testID="files-upload-camera"
            accessibilityRole="button"
            onPress={() => void handlePickAndUpload('camera')}
            style={styles.menuRow}
          >
            <PulseIcon name="video" size={18} color={tokens.colors.accent} />
            <Text style={[styles.menuRowText, { color: tokens.colors.textPrimary }]}>
              {t('chat.cameraOption')}
            </Text>
          </Pressable>
        </View>
      </InTreeSheetOverlay>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  topControls: {
    paddingHorizontal: 18,
    paddingTop: 12,
    paddingBottom: 6,
    gap: 8,
  },
  segmentedPill: {
    flexDirection: 'row',
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 4,
  },
  segmentBtn: {
    flex: 1,
    minHeight: 40,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  segmentText: {
    fontSize: 14,
    fontWeight: '700',
  },
  uploadingRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  errorBanner: {
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 14,
    paddingVertical: 10,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  errorText: {
    flex: 1,
    flexShrink: 1,
    fontSize: 13,
    fontWeight: '600',
  },
  retryBtn: {
    minHeight: 36,
    justifyContent: 'center',
    paddingHorizontal: 6,
  },
  retryText: {
    fontSize: 13,
    fontWeight: '700',
  },
  toastText: {
    fontSize: 12,
  },
  listContent: {
    paddingHorizontal: 18,
    paddingTop: 4,
  },
  fileRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    paddingVertical: 13,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  extBadge: {
    width: 48,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 2,
    paddingHorizontal: 4,
  },
  extBadgeText: {
    fontSize: 9,
    fontWeight: '800',
    letterSpacing: 0.3,
  },
  fileTextCol: {
    flex: 1,
    flexShrink: 1,
    gap: 3,
  },
  fileName: {
    fontSize: 15,
    fontWeight: '600',
  },
  fileSubtitle: {
    fontSize: 12,
  },
  menuHitbox: {
    minWidth: 44,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
  },
  mediaRow: {
    gap: 8,
    marginBottom: 8,
  },
  mediaTile: {
    flex: 1,
    aspectRatio: 1,
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    overflow: 'hidden',
  },
  mediaThumb: {
    width: '100%',
    height: '100%',
  },
  mediaPlaceholder: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    padding: 8,
    gap: 6,
  },
  mediaCaption: {
    fontSize: 11,
    textAlign: 'center',
  },
  emptyWrap: {
    alignItems: 'center',
    paddingVertical: 42,
    gap: 10,
  },
  emptyIconCircle: {
    width: 56,
    height: 56,
    borderRadius: 28,
    alignItems: 'center',
    justifyContent: 'center',
  },
  emptyTitle: {
    fontSize: 16,
    fontWeight: '700',
    textAlign: 'center',
  },
  emptySubtitle: {
    fontSize: 13,
    textAlign: 'center',
    lineHeight: 19,
    maxWidth: 290,
  },
  emptyCta: {
    minHeight: 42,
    paddingHorizontal: 20,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6,
  },
  emptyCtaText: {
    fontSize: 14,
    fontWeight: '700',
  },
  sheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 20,
  },
  handleRow: {
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 6,
  },
  handle: {
    width: 38,
    height: 4,
    borderRadius: 2,
  },
  sheetTitle: {
    fontSize: 16,
    fontWeight: '700',
    marginBottom: 8,
  },
  menuRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    minHeight: 50,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  menuRowText: {
    fontSize: 15,
    fontWeight: '600',
  },
  previewSheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    maxHeight: '82%',
    paddingHorizontal: 20,
    paddingTop: 14,
  },
  previewHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  previewStateBox: {
    paddingVertical: 36,
    alignItems: 'center',
  },
  previewScroll: {
    maxHeight: 420,
  },
  previewBody: {
    paddingVertical: 12,
    gap: 10,
  },
  truncatedHint: {
    fontSize: 12,
    fontStyle: 'italic',
  },
  mediaModalCard: {
    borderRadius: 22,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 16,
    gap: 12,
  },
  mediaModalImage: {
    width: '100%',
    height: 260,
    borderRadius: 12,
  },
  mediaModalFallback: {
    height: 180,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 10,
  },
  mediaModalFooter: {
    alignItems: 'center',
  },
});
