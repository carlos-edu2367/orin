import React, { useEffect, useMemo, useState } from 'react';
import { Image, Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { LinkPreviewItem } from '../api/types';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { validatePublicHttpUrl } from '../utils/url';
import { PulseIcon } from './PulseIcon';

export interface LinkPreviewCardProps {
  readonly item: LinkPreviewItem;
  readonly client?: OrinMobileClient | null;
  readonly pulseId?: string | null;
  readonly accountScope?: string;
  readonly testID?: string;
}

/**
 * Muse-style clean editorial link preview card.
 * Security invariant (P0-3 / P1-11):
 * - NEVER loads arbitrary external `image_url` over the network.
 * - Only renders a thumbnail when `thumbnail_library_item_id` (promoted `att_*`)
 *   is downloaded via Bearer-authenticated `downloadLibraryFileToCache`.
 * - Only invokes `Linking.openURL` after strict public `https://`/`http://` validation.
 */
export function LinkPreviewCard({
  item,
  client,
  pulseId,
  accountScope,
  testID,
}: LinkPreviewCardProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const [localThumbUri, setLocalThumbUri] = useState<string | null>(null);

  const validated = useMemo(() => validatePublicHttpUrl(item.url), [item.url]);
  const displayDomain = validated?.domain || item.domain;

  useEffect(() => {
    let active = true;
    const thumbId = item.thumbnail_library_item_id?.trim();
    if (!thumbId || !thumbId.startsWith('att_') || !client || !pulseId) {
      setLocalThumbUri(null);
      return undefined;
    }

    void client
      .downloadLibraryFileToCache(pulseId, thumbId, `${thumbId}.jpg`, {
        accountScope,
      })
      .then((res) => {
        if (active && res?.uri) {
          setLocalThumbUri(res.uri);
        }
      })
      .catch(() => {
        if (active) {
          setLocalThumbUri(null);
        }
      });

    return () => {
      active = false;
    };
  }, [accountScope, client, item.thumbnail_library_item_id, pulseId]);

  const handleOpen = () => {
    if (!validated) return;
    void Linking.openURL(validated.url).catch(() => undefined);
  };

  return (
    <Pressable
      testID={testID ?? 'link-preview-card'}
      accessibilityRole="link"
      accessibilityLabel={`${item.title} — ${displayDomain}`}
      accessibilityState={{ disabled: !validated }}
      disabled={!validated}
      onPress={handleOpen}
      style={[
        styles.card,
        {
          backgroundColor: tokens.colors.surface,
          borderColor: tokens.colors.glassBorder,
        },
      ]}
    >
      {localThumbUri ? (
        <Image
          testID="link-preview-local-thumb"
          source={{ uri: localThumbUri }}
          resizeMode="cover"
          style={[styles.thumbImage, { backgroundColor: tokens.colors.surfaceSubtle }]}
        />
      ) : null}

      <View style={styles.body}>
        <View style={styles.domainRow}>
          <View style={[styles.domainBadge, { backgroundColor: tokens.colors.accentSoft }]}>
            <PulseIcon name="link" size={12} color={tokens.colors.accent} />
          </View>
          <Text
            numberOfLines={1}
            maxFontSizeMultiplier={1.4}
            style={[
              styles.domainText,
              { color: tokens.colors.textMuted, fontSize: tokens.typography.size.xs },
            ]}
          >
            {displayDomain || t('chat.externalLink')}
          </Text>
        </View>

        <Text
          numberOfLines={2}
          maxFontSizeMultiplier={1.4}
          style={[
            styles.title,
            { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.sm },
          ]}
        >
          {item.title}
        </Text>

        {item.description ? (
          <Text
            numberOfLines={2}
            maxFontSizeMultiplier={1.4}
            style={[
              styles.description,
              { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.xs },
            ]}
          >
            {item.description}
          </Text>
        ) : null}
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  card: {
    marginTop: 8,
    borderRadius: 16,
    borderWidth: StyleSheet.hairlineWidth,
    overflow: 'hidden',
  },
  thumbImage: {
    width: '100%',
    height: 132,
  },
  body: {
    paddingHorizontal: 13,
    paddingVertical: 11,
    gap: 5,
  },
  domainRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
  },
  domainBadge: {
    width: 22,
    height: 22,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  domainText: {
    flex: 1,
    flexShrink: 1,
    fontWeight: '600',
  },
  title: {
    fontWeight: '700',
    lineHeight: 19,
  },
  description: {
    lineHeight: 17,
  },
});
