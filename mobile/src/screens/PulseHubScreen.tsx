import React, { useEffect, useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import Animated, {
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { CreatePulseInput, PulseInstance } from '../api/types';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { useI18n, type SupportedLocale } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import type { GlassIntensity, ThemePreference } from '../theme/tokens';

export interface PulseHubScreenProps {
  readonly pulses: readonly PulseInstance[];
  readonly activePulseId: string;
  readonly client: OrinMobileClient | null;
  readonly responseLanguage?: string;
  readonly onSelectPulse: (pulseId: string) => void;
  readonly onPulseCreated?: (pulse: PulseInstance) => void;
  readonly onResponseLanguageChange?: (language: string) => void;
  readonly onOpenStudio: () => void;
  readonly onOpenObjectives: () => void;
  readonly onOpenDiscord: () => void;
  readonly onOpenAccounts: () => void;
}

const PULSE_TEMPLATES: readonly {
  readonly id: string;
  readonly labelKey: string;
  readonly roleSummaryKey: string;
  readonly preset: string;
  readonly displayName: string;
}[] = [
  {
    id: 'companion',
    labelKey: 'studio.templateCompanion',
    roleSummaryKey: 'studio.templateCompanionRole',
    preset: 'aura',
    displayName: 'Nova',
  },
  {
    id: 'builder',
    labelKey: 'studio.templateBuilder',
    roleSummaryKey: 'studio.templateBuilderRole',
    preset: 'prism',
    displayName: 'Koda',
  },
  {
    id: 'focus',
    labelKey: 'studio.templateFocus',
    roleSummaryKey: 'studio.templateFocusRole',
    preset: 'solar',
    displayName: 'Sora',
  },
];

export function PulseHubScreen({
  pulses,
  activePulseId,
  client,
  responseLanguage = 'auto',
  onSelectPulse,
  onPulseCreated,
  onResponseLanguageChange,
  onOpenStudio,
  onOpenObjectives,
  onOpenDiscord,
  onOpenAccounts,
}: PulseHubScreenProps): React.ReactElement {
  const { tokens, mode, setMode, glassIntensity, setGlassIntensity } = useTheme();
  const { t, locale, setLocale } = useI18n();
  const insets = useSafeAreaInsets();

  const [showTemplatePicker, setShowTemplatePicker] = useState(false);
  const [creatingTemplate, setCreatingTemplate] = useState<string | null>(null);
  const [freeformLang, setFreeformLang] = useState(responseLanguage);
  const [hubError, setHubError] = useState<string | null>(null);

  const enterOpacity = useSharedValue(0);
  const enterY = useSharedValue(10);

  useEffect(() => {
    enterOpacity.value = withTiming(1, { duration: 260, easing: Easing.inOut(Easing.ease) });
    enterY.value = withSpring(0);
  }, [enterOpacity, enterY]);

  const enterStyle = useAnimatedStyle(() => ({
    opacity: enterOpacity.value,
    transform: [{ translateY: enterY.value }],
  }));

  const primaryPulses = pulses.filter((p) => p.is_primary);
  const extraPulses = pulses.filter((p) => !p.is_primary);

  const handleCreateFromTemplate = async (template: (typeof PULSE_TEMPLATES)[number]) => {
    if (!client || creatingTemplate) return;
    setHubError(null);
    setCreatingTemplate(template.id);
    try {
      const payload: CreatePulseInput = {
        display_name: template.displayName,
        template_id: template.id,
        role_summary: t(template.roleSummaryKey),
        mascot_family: 'orb',
        mascot_preset: template.preset,
        autonomy_level: 2,
      };
      const created = await client.createPulse(payload);
      onPulseCreated?.(created);
      onSelectPulse(created.pulse_id);
      setShowTemplatePicker(false);
    } catch {
      setHubError(t('studio.createFailed'));
    } finally {
      setCreatingTemplate(null);
    }
  };

  const handleLocaleChange = async (nextLocale: SupportedLocale) => {
    const previousLocale = locale;
    setHubError(null);
    setLocale(nextLocale);
    if (client) {
      try {
        await client.updatePreferences({ ui_locale: nextLocale });
      } catch {
        setLocale(previousLocale);
        setHubError(t('studio.preferencesUpdateFailed'));
      }
    }
  };

  const handleSaveResponseLanguage = async (nextLang: string) => {
    const previousLang = freeformLang;
    setHubError(null);
    setFreeformLang(nextLang);
    if (client) {
      try {
        await client.updatePreferences({ preferred_language: nextLang });
        onResponseLanguageChange?.(nextLang);
      } catch {
        setFreeformLang(previousLang);
        setHubError(t('studio.preferencesUpdateFailed'));
      }
    } else {
      onResponseLanguageChange?.(nextLang);
    }
  };

  const renderPulseRow = (pulse: PulseInstance) => {
    const selected = pulse.pulse_id === activePulseId;
    return (
      <Pressable
        key={pulse.pulse_id}
        testID={`hub-pulse-${pulse.pulse_id}`}
        accessibilityRole="button"
        onPress={() => onSelectPulse(pulse.pulse_id)}
        style={[
          styles.pulseRow,
          {
            backgroundColor: selected ? tokens.colors.accentSoft : tokens.colors.surfaceSubtle,
            borderColor: selected ? tokens.colors.accent : tokens.colors.glassBorder,
          },
        ]}
      >
        <PulseAvatarSkia
          family={pulse.mascot_family}
          preset={pulse.mascot_preset}
          mascotConfig={pulse.mascot_config}
          size={42}
          name={pulse.display_name}
        />
        <View style={styles.pulseRowText}>
          <View style={styles.pulseNameLine}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 15 }}>
              {pulse.display_name}
            </Text>
            {pulse.is_primary ? (
              <View style={[styles.badge, { backgroundColor: tokens.colors.accentSoft }]}>
                <Text style={{ color: tokens.colors.accent, fontSize: 11, fontWeight: '600' }}>
                  {t('studio.primaryBadge')}
                </Text>
              </View>
            ) : null}
          </View>
          {pulse.role_summary ? (
            <Text numberOfLines={1} style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
              {pulse.role_summary}
            </Text>
          ) : null}
        </View>
      </Pressable>
    );
  };

  return (
    <ScrollView
      testID="pulse-hub-screen"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
      contentContainerStyle={[
        styles.content,
        { paddingTop: Math.max(insets.top + 16, 24) },
      ]}
    >
      <Text
        style={[
          styles.heading,
          { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xxl },
        ]}
      >
        {t('studio.hubTitle')}
      </Text>
      <Text style={{ color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm }}>
        {t('studio.hubSubtitle')}
      </Text>

      {hubError ? (
        <Text
          testID="hub-mutation-error"
          style={{ color: tokens.colors.danger, fontSize: 13, fontWeight: '600' }}
        >
          {hubError}
        </Text>
      ) : null}

      {/* Open Minimalist Pulse Switcher (no stacked card boxes) */}
      <Animated.View style={[styles.sectionBlock, enterStyle]}>
        {primaryPulses.map(renderPulseRow)}
        {extraPulses.length > 0 ? (
          <>
            <Text style={[styles.sectionLabel, { color: tokens.colors.textMuted }]}>
              {t('studio.extrasSection')}
            </Text>
            {extraPulses.map(renderPulseRow)}
          </>
        ) : null}

        <Pressable
          testID="hub-new-pulse-button"
          accessibilityRole="button"
          onPress={() => setShowTemplatePicker((prev) => !prev)}
          style={[
            styles.newPulseBtn,
            {
              borderColor: tokens.colors.glassBorder,
              backgroundColor: tokens.colors.glassTint,
            },
          ]}
        >
          <Text style={{ color: tokens.colors.accent, fontWeight: '700', fontSize: 14 }}>
            + {t('studio.createPulse')}
          </Text>
        </Pressable>

        {showTemplatePicker ? (
          <View style={styles.templateRow}>
            {PULSE_TEMPLATES.map((tpl) => (
              <Pressable
                key={tpl.id}
                testID={`hub-template-${tpl.id}`}
                accessibilityRole="button"
                disabled={creatingTemplate !== null}
                onPress={() => void handleCreateFromTemplate(tpl)}
                style={[
                  styles.templateChip,
                  {
                    backgroundColor: tokens.colors.glassTint,
                    borderColor: tokens.colors.glassBorder,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                  {t(tpl.labelKey)}
                </Text>
              </Pressable>
            ))}
          </View>
        ) : null}
      </Animated.View>

      <View style={[styles.sectionHairline, { backgroundColor: tokens.colors.divider }]} />

      {/* Fluid Action Rows (anti-card minimalist list) */}
      <View style={styles.actionList}>
        <Pressable
          testID="hub-open-studio"
          accessibilityRole="button"
          onPress={onOpenStudio}
          style={[styles.actionRow, { borderBottomColor: tokens.colors.divider }]}
        >
          <View style={styles.actionRowText}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 16 }}>
              {t('studio.hubCardStudio')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardStudioDesc')}
            </Text>
          </View>
          <Text style={[styles.chevron, { color: tokens.colors.textMuted }]}>›</Text>
        </Pressable>

        <Pressable
          testID="hub-open-objectives"
          accessibilityRole="button"
          onPress={onOpenObjectives}
          style={[styles.actionRow, { borderBottomColor: tokens.colors.divider }]}
        >
          <View style={styles.actionRowText}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 16 }}>
              {t('studio.hubCardObjectives')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardObjectivesDesc')}
            </Text>
          </View>
          <Text style={[styles.chevron, { color: tokens.colors.textMuted }]}>›</Text>
        </Pressable>

        <Pressable
          testID="hub-open-discord"
          accessibilityRole="button"
          onPress={onOpenDiscord}
          style={[styles.actionRow, { borderBottomColor: tokens.colors.divider }]}
        >
          <View style={styles.actionRowText}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 16 }}>
              {t('studio.hubCardDiscord')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardDiscordDesc')}
            </Text>
          </View>
          <Text style={[styles.chevron, { color: tokens.colors.textMuted }]}>›</Text>
        </Pressable>

        <Pressable
          testID="hub-open-accounts"
          accessibilityRole="button"
          onPress={onOpenAccounts}
          style={[styles.actionRow, { borderBottomColor: 'transparent' }]}
        >
          <View style={styles.actionRowText}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 16 }}>
              {t('studio.hubCardAccounts')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardAccountsDesc')}
            </Text>
          </View>
          <Text style={[styles.chevron, { color: tokens.colors.textMuted }]}>›</Text>
        </Pressable>
      </View>

      <View style={[styles.sectionHairline, { backgroundColor: tokens.colors.divider }]} />

      {/* Open Language Section */}
      <View style={styles.sectionBlock}>
        <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary }]}>
          {t('studio.languageSection')}
        </Text>
        <Text style={{ color: tokens.colors.textMuted, fontSize: 12 }}>
          {t('studio.uiLanguageLabel')}
        </Text>
        <View style={styles.chipRow}>
          {(['en', 'pt-BR'] as const).map((loc) => (
            <Pressable
              key={loc}
              testID={`hub-locale-${loc}`}
              accessibilityRole="button"
              onPress={() => void handleLocaleChange(loc)}
              style={[
                styles.choiceChip,
                {
                  backgroundColor:
                    locale === loc ? tokens.colors.accent : tokens.colors.glassTint,
                  borderColor:
                    locale === loc ? tokens.colors.accent : tokens.colors.glassBorder,
                },
              ]}
            >
              <Text
                style={{
                  color: locale === loc ? tokens.colors.accentContrast : tokens.colors.textPrimary,
                  fontWeight: '600',
                  fontSize: 13,
                }}
              >
                {loc === 'en' ? 'English' : 'Português (BR)'}
              </Text>
            </Pressable>
          ))}
        </View>

        <Text style={{ color: tokens.colors.textMuted, fontSize: 12, marginTop: 6 }}>
          {t('studio.responseLanguageLabel')}
        </Text>
        <TextInput
          testID="hub-response-language-input"
          value={freeformLang}
          onChangeText={(nextLang) => void handleSaveResponseLanguage(nextLang)}
          placeholder={t('studio.responseLanguageAuto')}
          placeholderTextColor={tokens.colors.textMuted}
          style={[
            styles.input,
            {
              color: tokens.colors.textPrimary,
              backgroundColor: tokens.colors.glassTint,
              borderColor: tokens.colors.glassBorder,
            },
          ]}
        />
      </View>

      <View style={[styles.sectionHairline, { backgroundColor: tokens.colors.divider }]} />

      {/* Open Theme & Glass Intensity Section */}
      <View style={styles.sectionBlock}>
        <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary }]}>
          {t('studio.appearanceSection')}
        </Text>
        <View style={styles.chipRow}>
          {(['system', 'dark', 'light'] as readonly ThemePreference[]).map((pref) => (
            <Pressable
              key={pref}
              testID={`hub-theme-${pref}`}
              accessibilityRole="button"
              onPress={() => setMode(pref)}
              style={[
                styles.choiceChip,
                {
                  backgroundColor:
                    mode === pref ? tokens.colors.accent : tokens.colors.glassTint,
                  borderColor:
                    mode === pref ? tokens.colors.accent : tokens.colors.glassBorder,
                },
              ]}
            >
              <Text
                style={{
                  color: mode === pref ? tokens.colors.accentContrast : tokens.colors.textPrimary,
                  fontWeight: '600',
                  fontSize: 12,
                }}
              >
                {pref === 'system'
                  ? t('studio.themeSystem')
                  : pref === 'dark'
                    ? t('studio.themeDark')
                    : t('studio.themeLight')}
              </Text>
            </Pressable>
          ))}
        </View>

        <View style={styles.chipRow}>
          {(['subtle', 'standard', 'vivid'] as readonly GlassIntensity[]).map((level) => (
            <Pressable
              key={level}
              testID={`hub-glass-${level}`}
              accessibilityRole="button"
              onPress={() => setGlassIntensity(level)}
              style={[
                styles.choiceChip,
                {
                  backgroundColor:
                    glassIntensity === level ? tokens.colors.accentSoft : tokens.colors.glassTint,
                  borderColor:
                    glassIntensity === level ? tokens.colors.accent : tokens.colors.glassBorder,
                },
              ]}
            >
              <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 12 }}>
                {level === 'subtle'
                  ? t('studio.glassSubtle')
                  : level === 'standard'
                    ? t('studio.glassStandard')
                    : t('studio.glassVivid')}
              </Text>
            </Pressable>
          ))}
        </View>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  content: {
    paddingHorizontal: 22,
    paddingBottom: 34,
    gap: 16,
  },
  heading: {
    fontWeight: '700',
    letterSpacing: -0.6,
  },
  sectionBlock: {
    gap: 10,
  },
  sectionHairline: {
    height: 1,
    width: '100%',
  },
  sectionLabel: {
    fontSize: 11,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.8,
    marginTop: 6,
  },
  sectionTitle: {
    fontSize: 15,
    fontWeight: '700',
    letterSpacing: -0.2,
  },
  pulseRow: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 10,
    paddingHorizontal: 12,
    borderRadius: 18,
    borderWidth: 1,
    gap: 12,
  },
  pulseRowText: {
    flex: 1,
    gap: 2,
  },
  pulseNameLine: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  badge: {
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 999,
  },
  newPulseBtn: {
    height: 46,
    borderRadius: 999,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 4,
  },
  templateRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  templateChip: {
    paddingHorizontal: 14,
    paddingVertical: 9,
    borderRadius: 999,
    borderWidth: 1,
  },
  actionList: {
    gap: 2,
  },
  actionRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: 14,
    borderBottomWidth: 1,
    gap: 12,
  },
  actionRowText: {
    flex: 1,
    gap: 3,
  },
  chevron: {
    fontSize: 22,
    fontWeight: '300',
    lineHeight: 24,
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  choiceChip: {
    paddingHorizontal: 14,
    paddingVertical: 9,
    borderRadius: 999,
    borderWidth: 1,
  },
  input: {
    height: 46,
    borderRadius: 16,
    borderWidth: 1,
    paddingHorizontal: 14,
    fontSize: 14,
  },
});
