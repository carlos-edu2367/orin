import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { LiquidGlassCard } from './LiquidGlassCard';

export interface LinkedContextItem {
  readonly id: string;
  readonly title: string;
  readonly branch?: string | null;
  readonly relativeTime?: string | null;
  readonly kind?: 'code_session' | 'initiative' | 'branch';
  readonly conversationId?: string | null;
  readonly initiativeId?: string | null;
}

export interface LinkedContextCardProps {
  readonly item: LinkedContextItem;
  readonly onPress?: (item: LinkedContextItem) => void;
  readonly testID?: string;
}

export function LinkedContextCard({
  item,
  onPress,
  testID = 'linked-context-card',
}: LinkedContextCardProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();

  const subtitleParts: string[] = [];
  if (item.branch) {
    subtitleParts.push(t('chat.branchLabel', { branch: item.branch }));
  }
  if (item.relativeTime) {
    subtitleParts.push(item.relativeTime);
  }

  return (
    <Pressable
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={`${item.title}${item.branch ? `, ${item.branch}` : ''}`}
      onPress={() => onPress?.(item)}
      style={({ pressed }) => [styles.pressable, pressed ? styles.pressed : null]}
    >
      <LiquidGlassCard radius={tokens.radii.md} useShader={false} contentStyle={styles.cardContent}>
        <View style={styles.leftCluster}>
          <View style={[styles.dot, { backgroundColor: tokens.colors.accent }]} />
          <View style={styles.textBlock}>
            <Text
              numberOfLines={1}
              style={[
                styles.title,
                {
                  color: tokens.colors.textPrimary,
                  fontSize: tokens.typography.size.sm,
                },
              ]}
            >
              {item.title}
            </Text>
            {subtitleParts.length > 0 ? (
              <Text
                numberOfLines={1}
                style={[
                  styles.subtitle,
                  {
                    color: tokens.colors.textMuted,
                    fontSize: tokens.typography.size.xs,
                  },
                ]}
              >
                {subtitleParts.join(' · ')}
              </Text>
            ) : null}
          </View>
        </View>
        <Text
          style={[
            styles.chevron,
            {
              color: tokens.colors.textSecondary,
              fontSize: tokens.typography.size.md,
            },
          ]}
        >
          {'>'}
        </Text>
      </LiquidGlassCard>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  pressable: {
    marginTop: 8,
  },
  pressed: {
    opacity: 0.82,
  },
  cardContent: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 10,
    gap: 10,
  },
  leftCluster: {
    flexDirection: 'row',
    alignItems: 'center',
    flex: 1,
    gap: 10,
  },
  dot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  textBlock: {
    flex: 1,
  },
  title: {
    fontWeight: '600',
  },
  subtitle: {
    marginTop: 2,
  },
  chevron: {
    fontWeight: '600',
    paddingLeft: 4,
  },
});
