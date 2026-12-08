import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { PulseInstance } from '../api/types';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import type { MobileTabId } from './FloatingBottomDock';
import { PulseAvatarSkia } from './PulseAvatarSkia';
import { PulseIcon, type PulseIconName } from './PulseIcon';

export const HEADER_CONTENT_HEIGHT = 68;

export interface UnifiedPulseHeaderProps {
  readonly activePulse: PulseInstance;
  readonly activeTab: MobileTabId;
  readonly pendingCount?: number;
  readonly avatarState?: 'idle' | 'thinking' | 'speaking' | 'needs_approval';
  readonly onOpenHub: () => void;
  readonly onPressPulsePill: () => void;
  readonly onRightAction?: () => void;
  readonly rightActionBusy?: boolean;
}

function resolveRightActionConfig(
  tab: MobileTabId,
  t: (key: string) => string,
): { icon: PulseIconName; label: string; testID: string } {
  switch (tab) {
    case 'chat':
      return {
        icon: 'mic',
        label: t('header.actionVoice'),
        testID: 'header-action-voice',
      };
    case 'feed':
      return {
        icon: 'sliders',
        label: t('header.actionFeedInstructions'),
        testID: 'header-action-feed-instructions',
      };
    case 'ideas':
      return {
        icon: 'refresh',
        label: t('header.actionReflectIdeas'),
        testID: 'header-action-ideas-refresh',
      };
    case 'goals':
      return {
        icon: 'plus',
        label: t('header.actionAddGoal'),
        testID: 'header-action-goals-add',
      };
    case 'files':
      return {
        icon: 'plus',
        label: t('header.actionUploadFile'),
        testID: 'header-action-files-upload',
      };
  }
}

export function UnifiedPulseHeader({
  activePulse,
  activeTab,
  pendingCount = 0,
  avatarState = 'idle',
  onOpenHub,
  onPressPulsePill,
  onRightAction,
  rightActionBusy = false,
}: UnifiedPulseHeaderProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();
  const rightAction = resolveRightActionConfig(activeTab, t);

  const menuLabel =
    pendingCount > 0
      ? t('header.openMenuPending', { count: pendingCount })
      : t('header.openMenu');

  return (
    <View
      testID="unified-pulse-header"
      style={[
        styles.headerOuter,
        {
          paddingTop: insets.top,
          height: insets.top + HEADER_CONTENT_HEIGHT,
          backgroundColor: tokens.colors.background,
          borderBottomColor: tokens.colors.divider,
        },
      ]}
    >
      <View style={styles.headerRow}>
        {/* Left circular menu (=) button with optional pending blue dot */}
        <Pressable
          testID="header-menu-button"
          accessibilityRole="button"
          accessibilityLabel={menuLabel}
          onPress={() => {
            void Haptics.selectionAsync().catch(() => undefined);
            onOpenHub();
          }}
          style={[
            styles.circleBtn,
            {
              backgroundColor: tokens.colors.surface,
              borderColor: tokens.colors.glassBorder,
            },
          ]}
        >
          <PulseIcon name="menu" size={18} color={tokens.colors.textPrimary} />
          {pendingCount > 0 ? (
            <View
              testID="header-menu-pending-dot"
              style={[
                styles.pendingDot,
                {
                  backgroundColor: tokens.colors.accent,
                  borderColor: tokens.colors.background,
                },
              ]}
            />
          ) : null}
        </Pressable>

        {/* Center Skia avatar + Pulse name pill */}
        <Pressable
          testID="header-pulse-pill"
          accessibilityRole="button"
          accessibilityLabel={t('header.switchPulse', { name: activePulse.display_name })}
          onPress={() => {
            void Haptics.selectionAsync().catch(() => undefined);
            onPressPulsePill();
          }}
          style={styles.centerColumn}
        >
          <View style={styles.avatarWrap}>
            <PulseAvatarSkia
              family={activePulse.mascot_family}
              preset={activePulse.mascot_preset}
              mascotConfig={activePulse.mascot_config}
              state={avatarState}
              size={38}
              name={activePulse.display_name}
            />
          </View>
          <View
            style={[
              styles.namePill,
              {
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <Text
              numberOfLines={1}
              maxFontSizeMultiplier={1.4}
              style={[
                styles.namePillText,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xs },
              ]}
            >
              {activePulse.display_name}
            </Text>
          </View>
        </Pressable>

        {/* Right contextual action button */}
        <Pressable
          testID={rightAction.testID}
          accessibilityRole="button"
          accessibilityLabel={rightAction.label}
          accessibilityState={{ busy: rightActionBusy, disabled: !onRightAction || rightActionBusy }}
          disabled={!onRightAction || rightActionBusy}
          onPress={() => {
            void Haptics.selectionAsync().catch(() => undefined);
            onRightAction?.();
          }}
          style={[
            styles.circleBtn,
            {
              backgroundColor: tokens.colors.surface,
              borderColor: tokens.colors.glassBorder,
              opacity: !onRightAction || rightActionBusy ? 0.55 : 1,
            },
          ]}
        >
          <PulseIcon name={rightAction.icon} size={18} color={tokens.colors.textPrimary} />
        </Pressable>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  headerOuter: {
    width: '100%',
    borderBottomWidth: StyleSheet.hairlineWidth,
    justifyContent: 'flex-end',
    zIndex: 10,
  },
  headerRow: {
    height: HEADER_CONTENT_HEIGHT,
    paddingHorizontal: 16,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  circleBtn: {
    minWidth: 44,
    minHeight: 44,
    width: 44,
    height: 44,
    borderRadius: 22,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  pendingDot: {
    position: 'absolute',
    top: 8,
    right: 8,
    width: 9,
    height: 9,
    borderRadius: 5,
    borderWidth: 1.5,
  },
  centerColumn: {
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: 44,
    paddingHorizontal: 12,
  },
  avatarWrap: {
    marginBottom: -4,
  },
  namePill: {
    paddingHorizontal: 10,
    paddingVertical: 2,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    maxWidth: 150,
  },
  namePillText: {
    fontWeight: '700',
    letterSpacing: 0.1,
  },
});
