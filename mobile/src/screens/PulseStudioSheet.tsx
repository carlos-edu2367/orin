import React, { useMemo, useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { PulseInstance } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import {
  DOT_ACCESSORIES,
  DOT_COLOR_PALETTES,
  DOT_EYE_STYLES,
  DOT_GLASSES,
  DOT_SHAPES,
  PULSE_DOT_COLORS,
  PULSE_MASCOT_PRESETS,
  resolvePulseAvatarVisual,
  type DotAccessoryId,
  type DotEyeStyleId,
  type DotGlassesId,
  type DotShapeId,
  type MascotPreset,
  type PulseAvatarFamily,
  type PulseDotColorId,
} from '../components/pulseAvatarPaths';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export interface PulseStudioSheetProps {
  readonly pulse: PulseInstance;
  readonly client: OrinMobileClient | null;
  readonly onSaved?: (updated: PulseInstance) => void;
  readonly onClose: () => void;
}

type StudioTab = 'shape' | 'eyes' | 'glasses' | 'accessories' | 'mascots';

export function PulseStudioSheet({
  pulse,
  client,
  onSaved,
  onClose,
}: PulseStudioSheetProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();

  const initialVisual = useMemo(
    () => resolvePulseAvatarVisual(pulse.mascot_family, pulse.mascot_preset, pulse.mascot_config),
    [pulse.mascot_config, pulse.mascot_family, pulse.mascot_preset],
  );

  const [displayName, setDisplayName] = useState(pulse.display_name);
  const [family, setFamily] = useState<PulseAvatarFamily>(initialVisual.family);
  const [mascotPreset, setMascotPreset] = useState<MascotPreset>(
    initialVisual.family === 'mascot' ? (initialVisual.preset as MascotPreset) : 'orin_glass',
  );
  const [shape, setShape] = useState<DotShapeId>(initialVisual.shape);
  const [eyes, setEyes] = useState<DotEyeStyleId>(initialVisual.eyes);
  const [glasses, setGlasses] = useState<DotGlassesId>(initialVisual.glasses);
  const [accessory, setAccessory] = useState<DotAccessoryId>(initialVisual.accessory);
  const [color, setColor] = useState<PulseDotColorId>(initialVisual.color);
  const [autonomyLevel, setAutonomyLevel] = useState<number>(pulse.autonomy_level);
  const [responseLanguage, setResponseLanguage] = useState<string>(pulse.response_language ?? '');
  const [activeTab, setActiveTab] = useState<StudioTab>('shape');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const previewConfig = useMemo(
    () => ({
      shape,
      eyes,
      glasses,
      eyewear: glasses === 'sun' ? 'tinted' : glasses,
      accessory,
      color,
    }),
    [accessory, color, eyes, glasses, shape],
  );

  const handleSave = async () => {
    if (saving) return;
    setSaveError(null);
    setSaving(true);
    try {
      // The mobile studio cannot edit families it does not render (e.g. the desktop
      // `plush` characters). Only send the avatar fields when the person actually
      // changed the visual here, so saving the name or autonomy never downgrades it.
      const visualChanged =
        family !== initialVisual.family ||
        (family === 'mascot' && mascotPreset !== initialVisual.preset) ||
        shape !== initialVisual.shape ||
        eyes !== initialVisual.eyes ||
        glasses !== initialVisual.glasses ||
        accessory !== initialVisual.accessory ||
        color !== initialVisual.color;
      const keepsUnsupportedFamily = pulse.mascot_family === 'plush' && !visualChanged;
      const payload = {
        display_name: displayName.trim() || pulse.display_name,
        autonomy_level: autonomyLevel,
        response_language: responseLanguage.trim() || null,
        ...(keepsUnsupportedFamily
          ? {}
          : {
              mascot_family: family,
              // A preset only belongs to its own family: leaving `plush` (or switching
              // between families) must not carry the old preset id into the orb family.
              mascot_preset:
                family === 'mascot'
                  ? mascotPreset
                  : pulse.mascot_family === 'orb'
                    ? pulse.mascot_preset || 'aura'
                    : 'aura',
              mascot_config: previewConfig,
            }),
      };
      if (client) {
        const updated = await client.updatePulse(pulse.pulse_id, payload);
        void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(
          () => undefined,
        );
        onSaved?.(updated);
      } else {
        onSaved?.({
          ...pulse,
          ...payload,
        });
      }
      onClose();
    } catch {
      setSaveError(t('studio.saveFailed'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <View
      testID="pulse-studio-sheet"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      <View style={styles.header}>
        <Text style={[styles.title, { color: tokens.colors.textPrimary }]}>
          {t('studio.editPulse')}
        </Text>
        <Pressable testID="studio-close-button" onPress={onClose}>
          <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
            {t('common.close')}
          </Text>
        </Pressable>
      </View>

      <ScrollView contentContainerStyle={styles.scrollContent}>
        {/* Live Preview */}
        <View style={styles.previewWrap}>
          <PulseAvatarSkia
            family={family}
            preset={family === 'mascot' ? mascotPreset : pulse.mascot_preset}
            mascotConfig={previewConfig}
            state="idle"
            size={128}
            name={displayName}
          />
        </View>

        {/* Display Name */}
        <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('studio.nameLabel')}
          </Text>
          <TextInput
            testID="studio-name-input"
            value={displayName}
            onChangeText={setDisplayName}
            style={[
              styles.input,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surfaceSubtle,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />

          {/* Modular Customizer Tabs */}
          <View style={styles.tabRow}>
            {(
              [
                ['shape', t('studio.shapeLabel')],
                ['eyes', t('studio.eyesLabel')],
                ['glasses', t('studio.eyewearLabel')],
                ['accessories', t('studio.accessoryLabel')],
                ['mascots', t('studio.familyMascot')],
              ] as const
            ).map(([tabId, label]) => (
              <Pressable
                key={tabId}
                testID={`studio-tab-${tabId}`}
                accessibilityRole="tab"
                onPress={() => setActiveTab(tabId)}
                style={[
                  styles.tabChip,
                  {
                    backgroundColor:
                      activeTab === tabId ? tokens.colors.accent : tokens.colors.surfaceSubtle,
                  },
                ]}
              >
                <Text
                  style={{
                    color:
                      activeTab === tabId
                        ? tokens.colors.accentContrast
                        : tokens.colors.textPrimary,
                    fontWeight: '600',
                    fontSize: 12,
                  }}
                >
                  {label}
                </Text>
              </Pressable>
            ))}
          </View>

          {activeTab === 'shape' ? (
            <View style={styles.optionsGrid}>
              {DOT_SHAPES.map((item) => (
                <Pressable
                  key={item}
                  testID={`studio-shape-${item}`}
                  onPress={() => {
                    setFamily('orb');
                    setShape(item);
                  }}
                  style={[
                    styles.optionPill,
                    {
                      backgroundColor:
                        family === 'orb' && shape === item
                          ? tokens.colors.accentSoft
                          : tokens.colors.surfaceSubtle,
                      borderColor:
                        family === 'orb' && shape === item
                          ? tokens.colors.accent
                          : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                    {t(`studio.shapes.${item}`)}
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {activeTab === 'eyes' ? (
            <View style={styles.optionsGrid}>
              {DOT_EYE_STYLES.map((item) => (
                <Pressable
                  key={item}
                  testID={`studio-eyes-${item}`}
                  onPress={() => setEyes(item)}
                  style={[
                    styles.optionPill,
                    {
                      backgroundColor:
                        eyes === item ? tokens.colors.accentSoft : tokens.colors.surfaceSubtle,
                      borderColor:
                        eyes === item ? tokens.colors.accent : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                    {t(`studio.eyes.${item}`)}
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {activeTab === 'glasses' ? (
            <View style={styles.optionsGrid}>
              {DOT_GLASSES.map((item) => (
                <Pressable
                  key={item}
                  testID={`studio-glasses-${item}`}
                  onPress={() => setGlasses(item)}
                  style={[
                    styles.optionPill,
                    {
                      backgroundColor:
                        glasses === item ? tokens.colors.accentSoft : tokens.colors.surfaceSubtle,
                      borderColor:
                        glasses === item ? tokens.colors.accent : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                    {t(`studio.eyewear.${item}`)}
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {activeTab === 'accessories' ? (
            <View style={styles.optionsGrid}>
              {DOT_ACCESSORIES.map((item) => (
                <Pressable
                  key={item}
                  testID={`studio-accessory-${item}`}
                  onPress={() => setAccessory(item)}
                  style={[
                    styles.optionPill,
                    {
                      backgroundColor:
                        accessory === item
                          ? tokens.colors.accentSoft
                          : tokens.colors.surfaceSubtle,
                      borderColor:
                        accessory === item ? tokens.colors.accent : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                    {t(`studio.accessories.${item}`)}
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {activeTab === 'mascots' ? (
            <View style={styles.optionsGrid}>
              {PULSE_MASCOT_PRESETS.map((item) => (
                <Pressable
                  key={item}
                  testID={`studio-mascot-${item}`}
                  onPress={() => {
                    setFamily('mascot');
                    setMascotPreset(item);
                  }}
                  style={[
                    styles.optionPill,
                    {
                      backgroundColor:
                        family === 'mascot' && mascotPreset === item
                          ? tokens.colors.accentSoft
                          : tokens.colors.surfaceSubtle,
                      borderColor:
                        family === 'mascot' && mascotPreset === item
                          ? tokens.colors.accent
                          : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                    {t(`studio.mascots.${item}`)}
                  </Text>
                </Pressable>
              ))}
            </View>
          ) : null}

          {/* 10 Pastel Swatches */}
          <Text style={[styles.label, { color: tokens.colors.textSecondary, marginTop: 6 }]}>
            {t('studio.colorLabel')}
          </Text>
          <View style={styles.swatchRow}>
            {PULSE_DOT_COLORS.map((colorId) => (
              <Pressable
                key={colorId}
                testID={`studio-color-${colorId}`}
                accessibilityLabel={t(`studio.colors.${colorId}`)}
                onPress={() => setColor(colorId)}
                style={[
                  styles.swatch,
                  {
                    backgroundColor: DOT_COLOR_PALETTES[colorId].swatch,
                    borderColor: color === colorId ? tokens.colors.accent : 'transparent',
                    borderWidth: color === colorId ? 3 : 1,
                  },
                ]}
              />
            ))}
          </View>
        </LiquidGlassCard>

        {/* Tactile Autonomy Level 0-4 */}
        <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('studio.autonomySection')}
          </Text>
          <View style={styles.autonomyStack}>
            {[0, 1, 2, 3, 4].map((level) => {
              const selected = autonomyLevel === level;
              return (
                <Pressable
                  key={level}
                  testID={`studio-autonomy-${level}`}
                  accessibilityRole="button"
                  onPress={() => {
                    void Haptics.selectionAsync().catch(() => undefined);
                    setAutonomyLevel(level);
                  }}
                  style={[
                    styles.autonomyCard,
                    {
                      backgroundColor: selected
                        ? tokens.colors.accentSoft
                        : tokens.colors.surfaceSubtle,
                      borderColor: selected ? tokens.colors.accent : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 14 }}>
                    {level} · {t(`studio.autonomyLevels.${level}.name`)}
                  </Text>
                  <Text style={{ color: tokens.colors.textSecondary, fontSize: 12, marginTop: 2 }}>
                    {t(`studio.autonomyLevels.${level}.description`)}
                  </Text>
                </Pressable>
              );
            })}
          </View>

          <Text style={[styles.label, { color: tokens.colors.textSecondary, marginTop: 8 }]}>
            {t('studio.responseLanguageLabel')}
          </Text>
          <TextInput
            testID="studio-response-language-input"
            value={responseLanguage}
            onChangeText={setResponseLanguage}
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

        {saveError ? (
          <Text
            testID="studio-save-error"
            style={{ color: tokens.colors.danger, fontSize: 13, fontWeight: '600' }}
          >
            {saveError}
          </Text>
        ) : null}

        <Pressable
          testID="studio-save-button"
          accessibilityRole="button"
          disabled={saving}
          onPress={() => void handleSave()}
          style={[
            styles.saveButton,
            {
              backgroundColor: tokens.colors.accent,
              borderRadius: tokens.radii.pill,
              opacity: saving ? 0.6 : 1,
            },
          ]}
        >
          <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 16 }}>
            {t('common.save')}
          </Text>
        </Pressable>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 20,
    paddingTop: 18,
    paddingBottom: 12,
  },
  title: {
    fontSize: 20,
    fontWeight: '700',
  },
  scrollContent: {
    paddingHorizontal: 18,
    paddingBottom: 34,
    gap: 14,
  },
  previewWrap: {
    alignItems: 'center',
    paddingVertical: 8,
  },
  cardBody: {
    padding: 16,
    gap: 10,
  },
  label: {
    fontSize: 12,
    fontWeight: '600',
  },
  input: {
    height: 44,
    borderRadius: 14,
    borderWidth: 1,
    paddingHorizontal: 12,
    fontSize: 15,
  },
  tabRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
    marginTop: 4,
  },
  tabChip: {
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 999,
  },
  optionsGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  optionPill: {
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 999,
    borderWidth: 1,
  },
  swatchRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 10,
  },
  swatch: {
    width: 30,
    height: 30,
    borderRadius: 15,
  },
  autonomyStack: {
    gap: 8,
  },
  autonomyCard: {
    padding: 12,
    borderRadius: 16,
    borderWidth: 1,
  },
  saveButton: {
    height: 52,
    alignItems: 'center',
    justifyContent: 'center',
  },
});
