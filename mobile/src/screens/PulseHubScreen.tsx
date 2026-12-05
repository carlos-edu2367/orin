import React, { useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { CreatePulseInput, PulseInstance } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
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

      {/* Pulse Switcher */}
      <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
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
          style={[styles.newPulseBtn, { borderColor: tokens.colors.accent }]}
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
                style={[styles.templateChip, { backgroundColor: tokens.colors.surfaceSubtle }]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                  {t(tpl.labelKey)}
                </Text>
              </Pressable>
            ))}
          </View>
        ) : null}
      </LiquidGlassCard>

      {/* Quick Sheet Cards */}
      <View style={styles.sheetCardsGrid}>
        <Pressable testID="hub-open-studio" accessibilityRole="button" onPress={onOpenStudio}>
          <LiquidGlassCard radius={tokens.radii.lg} contentStyle={styles.quickCard}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 16 }}>
              {t('studio.hubCardStudio')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardStudioDesc')}
            </Text>
          </LiquidGlassCard>
        </Pressable>

        <Pressable testID="hub-open-objectives" accessibilityRole="button" onPress={onOpenObjectives}>
          <LiquidGlassCard radius={tokens.radii.lg} contentStyle={styles.quickCard}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 16 }}>
              {t('studio.hubCardObjectives')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardObjectivesDesc')}
            </Text>
          </LiquidGlassCard>
        </Pressable>

        <Pressable testID="hub-open-discord" accessibilityRole="button" onPress={onOpenDiscord}>
          <LiquidGlassCard radius={tokens.radii.lg} contentStyle={styles.quickCard}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 16 }}>
              {t('studio.hubCardDiscord')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardDiscordDesc')}
            </Text>
          </LiquidGlassCard>
        </Pressable>

        <Pressable testID="hub-open-accounts" accessibilityRole="button" onPress={onOpenAccounts}>
          <LiquidGlassCard radius={tokens.radii.lg} contentStyle={styles.quickCard}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 16 }}>
              {t('studio.hubCardAccounts')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('studio.hubCardAccountsDesc')}
            </Text>
          </LiquidGlassCard>
        </Pressable>
      </View>

      {/* Language Selector */}
      <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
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
                    locale === loc ? tokens.colors.accent : tokens.colors.surfaceSubtle,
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
              backgroundColor: tokens.colors.surfaceSubtle,
              borderColor: tokens.colors.glassBorder,
            },
          ]}
        />
      </LiquidGlassCard>

      {/* Theme & Glass Intensity */}
      <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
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
                    mode === pref ? tokens.colors.accent : tokens.colors.surfaceSubtle,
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
                    glassIntensity === level ? tokens.colors.accentSoft : tokens.colors.surfaceSubtle,
                  borderColor:
                    glassIntensity === level ? tokens.colors.accent : tokens.colors.glassBorder,
                  borderWidth: 1,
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
      </LiquidGlassCard>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  content: {
    paddingHorizontal: 18,
    paddingBottom: 28,
    gap: 14,
  },
  heading: {
    fontWeight: '700',
  },
  cardBody: {
    padding: 16,
    gap: 10,
  },
  sectionLabel: {
    fontSize: 11,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.6,
    marginTop: 4,
  },
  sectionTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  pulseRow: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 10,
    borderRadius: 16,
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
    height: 44,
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
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 999,
  },
  sheetCardsGrid: {
    gap: 10,
  },
  quickCard: {
    padding: 16,
    gap: 4,
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  choiceChip: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
  },
  input: {
    height: 44,
    borderRadius: 14,
    borderWidth: 1,
    paddingHorizontal: 12,
    fontSize: 14,
  },
});
