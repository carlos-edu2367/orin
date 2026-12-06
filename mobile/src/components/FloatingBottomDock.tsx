import React, { useEffect } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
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
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { LiquidGlassCard } from './LiquidGlassCard';

export type MobileTabId = 'feed' | 'chat' | 'hub';

export interface FloatingBottomDockProps {
  readonly activeTab: MobileTabId;
  readonly onSelectTab: (tab: MobileTabId) => void;
  readonly pendingCount?: number;
  readonly voiceActive?: boolean;
}

export function FloatingBottomDock({
  activeTab,
  onSelectTab,
  pendingCount = 0,
  voiceActive = false,
}: FloatingBottomDockProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const handlePress = (tab: MobileTabId) => {
    void Haptics.selectionAsync().catch(() => undefined);
    onSelectTab(tab);
  };

  const isChatHighlighted = activeTab === 'chat' || voiceActive;
  const pulseBeacon = useSharedValue(1);
  const pillScale = useSharedValue(1);

  useEffect(() => {
    if (isChatHighlighted) {
      pulseBeacon.value = withRepeat(
        withSequence(
          withTiming(1.3, { duration: 1100, easing: Easing.inOut(Easing.ease) }),
          withTiming(0.88, { duration: 1100, easing: Easing.inOut(Easing.ease) }),
        ),
        -1,
        true,
      );
      pillScale.value = withSpring(1.02);
    } else {
      pulseBeacon.value = withTiming(1, { duration: 240 });
      pillScale.value = withSpring(1);
    }
  }, [isChatHighlighted, pillScale, pulseBeacon]);

  const animatedBeaconStyle = useAnimatedStyle(() => ({
    transform: [{ scale: pulseBeacon.value }],
  }));

  const animatedPillStyle = useAnimatedStyle(() => ({
    transform: [{ scale: pillScale.value }],
  }));

  return (
    <View
      style={[
        styles.outer,
        {
          paddingBottom: Math.max(insets.bottom, tokens.spacing.sm),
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
        {/* Left: Home / Feed */}
        <Pressable
          testID="tab-feed"
          accessibilityRole="tab"
          accessibilityState={{ selected: activeTab === 'feed' }}
          accessibilityLabel={t('dock.feed')}
          onPress={() => handlePress('feed')}
          style={[
            styles.iconButton,
            activeTab === 'feed' ? { backgroundColor: tokens.colors.accentSoft } : null,
          ]}
        >
          <View style={styles.homeGlyph}>
            <View
              style={[
                styles.homeRoof,
                {
                  borderColor:
                    activeTab === 'feed' ? tokens.colors.accent : tokens.colors.textSecondary,
                },
              ]}
            />
            <View
              style={[
                styles.homeBase,
                {
                  borderColor:
                    activeTab === 'feed' ? tokens.colors.accent : tokens.colors.textSecondary,
                },
              ]}
            />
          </View>
          {pendingCount > 0 ? (
            <View
              testID="tab-feed-badge"
              style={[styles.badge, { backgroundColor: tokens.colors.accent }]}
            >
              <Text style={[styles.badgeText, { color: tokens.colors.accentContrast }]}>
                {pendingCount > 99 ? '99+' : String(pendingCount)}
              </Text>
            </View>
          ) : null}
        </Pressable>

        {/* Center: Active Pulse pill */}
        <Animated.View style={animatedPillStyle}>
        <Pressable
          testID="tab-chat"
          accessibilityRole="tab"
          accessibilityState={{ selected: isChatHighlighted }}
          accessibilityLabel={t('dock.chat')}
          onPress={() => handlePress('chat')}
          style={[
            styles.centerPill,
            {
              backgroundColor: isChatHighlighted
                ? tokens.colors.accent
                : tokens.colors.surfaceSubtle,
            },
          ]}
        >
          <View
            style={[
              styles.pulseDotOuter,
              {
                borderColor: isChatHighlighted
                  ? tokens.colors.accentContrast
                  : tokens.colors.textSecondary,
              },
            ]}
          >
            <Animated.View
              style={[
                styles.pulseDotInner,
                {
                  backgroundColor: isChatHighlighted
                    ? tokens.colors.accentContrast
                    : tokens.colors.textSecondary,
                },
                animatedBeaconStyle,
              ]}
            />
          </View>
          <Text
            style={[
              styles.centerLabel,
              {
                color: isChatHighlighted
                  ? tokens.colors.accentContrast
                  : tokens.colors.textSecondary,
              },
            ]}
          >
            {t('dock.chat')}
          </Text>
        </Pressable>
        </Animated.View>

        {/* Right: Grid / Hub */}
        <Pressable
          testID="tab-hub"
          accessibilityRole="tab"
          accessibilityState={{ selected: activeTab === 'hub' }}
          accessibilityLabel={t('dock.hub')}
          onPress={() => handlePress('hub')}
          style={[
            styles.iconButton,
            activeTab === 'hub' ? { backgroundColor: tokens.colors.accentSoft } : null,
          ]}
        >
          <View style={styles.gridGlyph}>
            {[0, 1, 2, 3].map((idx) => (
              <View
                key={idx}
                style={[
                  styles.gridDot,
                  {
                    backgroundColor:
                      activeTab === 'hub' ? tokens.colors.accent : tokens.colors.textSecondary,
                  },
                ]}
              />
            ))}
          </View>
        </Pressable>
      </LiquidGlassCard>
    </View>
  );
}

const styles = StyleSheet.create({
  outer: {
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 24,
    paddingTop: 8,
  },
  dockShell: {
    minWidth: 236,
  },
  dockContent: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 10,
    paddingVertical: 7,
    gap: 10,
  },
  iconButton: {
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
    position: 'relative',
  },
  homeGlyph: {
    width: 18,
    height: 18,
    alignItems: 'center',
    justifyContent: 'center',
  },
  homeRoof: {
    width: 12,
    height: 12,
    borderTopWidth: 2,
    borderLeftWidth: 2,
    transform: [{ rotate: '45deg' }, { translateY: 3 }],
  },
  homeBase: {
    width: 13,
    height: 8,
    borderLeftWidth: 2,
    borderRightWidth: 2,
    borderBottomWidth: 2,
    borderBottomLeftRadius: 2,
    borderBottomRightRadius: 2,
    marginTop: -4,
  },
  badge: {
    position: 'absolute',
    top: 4,
    right: 2,
    minWidth: 18,
    height: 18,
    borderRadius: 9,
    paddingHorizontal: 4,
    alignItems: 'center',
    justifyContent: 'center',
  },
  badgeText: {
    fontSize: 10,
    fontWeight: '700',
  },
  centerPill: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    height: 42,
    paddingHorizontal: 18,
    borderRadius: 999,
    gap: 8,
  },
  pulseDotOuter: {
    width: 16,
    height: 16,
    borderRadius: 8,
    borderWidth: 1.8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  pulseDotInner: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  centerLabel: {
    fontSize: 13,
    fontWeight: '600',
  },
  gridGlyph: {
    width: 16,
    height: 16,
    flexDirection: 'row',
    flexWrap: 'wrap',
    justifyContent: 'space-between',
    alignContent: 'space-between',
  },
  gridDot: {
    width: 6,
    height: 6,
    borderRadius: 2,
  },
});
