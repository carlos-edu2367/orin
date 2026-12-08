import React from 'react';
import { Pressable, StyleSheet, View } from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { LiquidGlassCard } from './LiquidGlassCard';
import { PulseIcon, type PulseIconName } from './PulseIcon';

export type MobileTabId = 'chat' | 'feed' | 'ideas' | 'goals' | 'files';

export const DOCK_HEIGHT = 56;

export interface FloatingBottomDockProps {
  readonly activeTab: MobileTabId;
  readonly onSelectTab: (tab: MobileTabId) => void;
  readonly feedPendingCount?: number;
  readonly ideasPendingCount?: number;
  readonly pendingCount?: number;
  readonly voiceActive?: boolean;
  readonly hidden?: boolean;
}

const TAB_ITEMS: readonly { readonly id: MobileTabId; readonly icon: PulseIconName }[] = [
  { id: 'chat', icon: 'chat' },
  { id: 'feed', icon: 'feed' },
  { id: 'ideas', icon: 'ideas' },
  { id: 'goals', icon: 'goals' },
  { id: 'files', icon: 'files' },
];

export function FloatingBottomDock({
  activeTab,
  onSelectTab,
  feedPendingCount = 0,
  ideasPendingCount = 0,
  pendingCount = 0,
  voiceActive = false,
  hidden = false,
}: FloatingBottomDockProps): React.ReactElement | null {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  if (hidden) {
    return null;
  }

  const effectiveIdeasBadge = ideasPendingCount > 0 ? ideasPendingCount : pendingCount;

  const handlePress = (tab: MobileTabId) => {
    void Haptics.selectionAsync().catch(() => undefined);
    onSelectTab(tab);
  };

  return (
    <View
      style={[
        styles.outer,
        {
          paddingBottom: Math.max(insets.bottom, 12),
        },
      ]}
      pointerEvents="box-none"
    >
      <LiquidGlassCard
        testID="floating-bottom-dock"
        radius={tokens.radii.pill}
        elevated
        style={styles.dockShell}
        contentStyle={styles.dockContent}
      >
        {TAB_ITEMS.map((item) => {
          const isSelected = activeTab === item.id || (item.id === 'chat' && voiceActive);
          const showDot =
            (item.id === 'ideas' && effectiveIdeasBadge > 0) ||
            (item.id === 'feed' && feedPendingCount > 0);
          return (
            <Pressable
              key={item.id}
              testID={`tab-${item.id}`}
              accessibilityRole="tab"
              accessibilityState={{ selected: isSelected }}
              accessibilityLabel={t(`dock.${item.id}`)}
              onPress={() => handlePress(item.id)}
              style={[
                styles.tabButton,
                isSelected ? { backgroundColor: tokens.colors.accentSoft } : null,
              ]}
            >
              <PulseIcon
                name={item.icon}
                size={21}
                color={isSelected ? tokens.colors.accent : tokens.colors.textSecondary}
                strokeWidth={isSelected ? 2.1 : 1.75}
              />
              {showDot ? (
                <View
                  testID={`tab-${item.id}-badge`}
                  style={[
                    styles.dotBadge,
                    {
                      backgroundColor: tokens.colors.accent,
                      borderColor: tokens.colors.surface,
                    },
                  ]}
                />
              ) : null}
            </Pressable>
          );
        })}
      </LiquidGlassCard>
    </View>
  );
}

const styles = StyleSheet.create({
  outer: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    alignItems: 'center',
    paddingHorizontal: 18,
    zIndex: 20,
  },
  dockShell: {
    width: '100%',
    maxWidth: 368,
    minHeight: DOCK_HEIGHT,
  },
  dockContent: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 10,
    paddingVertical: 6,
  },
  tabButton: {
    minWidth: 48,
    minHeight: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
  },
  dotBadge: {
    position: 'absolute',
    top: 8,
    right: 10,
    width: 8,
    height: 8,
    borderRadius: 4,
    borderWidth: 1.5,
  },
});
