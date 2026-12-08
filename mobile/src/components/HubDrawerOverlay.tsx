import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { PulseInstance } from '../api/types';
import { useI18n } from '../i18n';
import { PulseHubScreen } from '../screens/PulseHubScreen';
import { useTheme } from '../theme/ThemeContext';
import { InTreeSheetOverlay } from './InTreeSheetOverlay';
import { PulseIcon } from './PulseIcon';

export interface HubDrawerOverlayProps {
  readonly visible: boolean;
  readonly pulses: readonly PulseInstance[];
  readonly activePulseId: string;
  readonly client: OrinMobileClient | null;
  readonly responseLanguage?: string;
  readonly onClose: () => void;
  readonly onSelectPulse: (pulseId: string) => void;
  readonly onPulseCreated?: (pulse: PulseInstance) => void;
  readonly onResponseLanguageChange?: (language: string) => void;
  readonly onOpenStudio: () => void;
  readonly onOpenObjectives: () => void;
  readonly onOpenDiscord: () => void;
  readonly onOpenAccounts: () => void;
}

export function HubDrawerOverlay({
  visible,
  pulses,
  activePulseId,
  client,
  responseLanguage,
  onClose,
  onSelectPulse,
  onPulseCreated,
  onResponseLanguageChange,
  onOpenStudio,
  onOpenObjectives,
  onOpenDiscord,
  onOpenAccounts,
}: HubDrawerOverlayProps): React.ReactElement | null {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  return (
    <InTreeSheetOverlay
      visible={visible}
      onClose={onClose}
      closeLabel={t('common.close')}
      testID="hub-drawer-overlay"
      align="full"
    >
      <View
        style={[
          styles.drawerContainer,
          {
            backgroundColor: tokens.colors.background,
            paddingTop: insets.top,
          },
        ]}
      >
        <View
          style={[
            styles.topBar,
            {
              borderBottomColor: tokens.colors.divider,
            },
          ]}
        >
          <Text
            maxFontSizeMultiplier={1.4}
            style={[styles.topTitle, { color: tokens.colors.textPrimary }]}
          >
            {t('hub.title')}
          </Text>
          <Pressable
            testID="hub-drawer-close"
            accessibilityRole="button"
            accessibilityLabel={t('common.close')}
            onPress={onClose}
            style={[
              styles.closeBtn,
              {
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <PulseIcon name="close" size={18} color={tokens.colors.textPrimary} />
          </Pressable>
        </View>
        <View style={styles.body}>
          <PulseHubScreen
            pulses={pulses}
            activePulseId={activePulseId}
            client={client}
            responseLanguage={responseLanguage}
            onSelectPulse={(pulseId) => {
              onSelectPulse(pulseId);
              onClose();
            }}
            onPulseCreated={onPulseCreated}
            onResponseLanguageChange={onResponseLanguageChange}
            onOpenStudio={() => {
              onClose();
              onOpenStudio();
            }}
            onOpenObjectives={() => {
              onClose();
              onOpenObjectives();
            }}
            onOpenDiscord={() => {
              onClose();
              onOpenDiscord();
            }}
            onOpenAccounts={() => {
              onClose();
              onOpenAccounts();
            }}
          />
        </View>
      </View>
    </InTreeSheetOverlay>
  );
}

const styles = StyleSheet.create({
  drawerContainer: {
    flex: 1,
  },
  topBar: {
    height: 56,
    paddingHorizontal: 18,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  topTitle: {
    fontSize: 18,
    fontWeight: '700',
  },
  closeBtn: {
    minWidth: 44,
    minHeight: 44,
    width: 44,
    height: 44,
    borderRadius: 22,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  body: {
    flex: 1,
  },
});
