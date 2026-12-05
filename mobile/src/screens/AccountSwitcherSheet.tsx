import React, { useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { useI18n } from '../i18n';
import { useAccounts } from '../state/AccountsContext';
import type { StoredAccount } from '../storage/types';
import { useTheme } from '../theme/ThemeContext';

export interface AccountSwitcherSheetProps {
  readonly onAddAccount: () => void;
  readonly onSwitched?: (accountKey: string) => void;
  readonly onClose: () => void;
}

export function AccountSwitcherSheet({
  onAddAccount,
  onSwitched,
  onClose,
}: AccountSwitcherSheetProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const { accounts, activeAccountKey, switchAccount, removeAccount } = useAccounts();

  const [confirmRemoveAccount, setConfirmRemoveAccount] = useState<StoredAccount | null>(null);
  const [removingKey, setRemovingKey] = useState<string | null>(null);

  const handleSwitch = (accountKey: string) => {
    switchAccount(accountKey);
    onSwitched?.(accountKey);
    onClose();
  };

  const handleConfirmRemove = async () => {
    if (!confirmRemoveAccount || removingKey) return;
    const targetKey = confirmRemoveAccount.accountKey;
    setRemovingKey(targetKey);
    try {
      await removeAccount(targetKey);
      setConfirmRemoveAccount(null);
    } finally {
      setRemovingKey(null);
    }
  };

  return (
    <View
      testID="account-switcher-sheet"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      <View style={styles.header}>
        <Text style={[styles.title, { color: tokens.colors.textPrimary }]}>
          {t('accounts.title')}
        </Text>
        <Pressable testID="accounts-close-button" onPress={onClose}>
          <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
            {t('common.close')}
          </Text>
        </Pressable>
      </View>

      <ScrollView contentContainerStyle={styles.content}>
        <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
          {t('accounts.subtitle')}
        </Text>

        {accounts.map((account) => {
          const isActive = account.accountKey === activeAccountKey;
          return (
            <LiquidGlassCard
              key={account.accountKey}
              testID={`account-row-${account.accountKey}`}
              radius={tokens.radii.card}
              style={isActive ? { borderColor: tokens.colors.accent } : undefined}
              contentStyle={styles.accountBody}
            >
              <Pressable
                testID={`account-switch-${account.accountKey}`}
                accessibilityRole="button"
                onPress={() => handleSwitch(account.accountKey)}
                style={styles.accountMain}
              >
                <View style={styles.statusHeader}>
                  <View
                    style={[
                      styles.statusDot,
                      {
                        backgroundColor: account.online
                          ? tokens.colors.success
                          : tokens.colors.textMuted,
                      },
                    ]}
                  />
                  <Text
                    style={{
                      color: tokens.colors.textPrimary,
                      fontWeight: '700',
                      fontSize: 16,
                      flex: 1,
                    }}
                  >
                    {account.displayName}
                  </Text>
                  {isActive ? (
                    <View
                      testID={`account-active-badge-${account.accountKey}`}
                      style={[styles.activePill, { backgroundColor: tokens.colors.accentSoft }]}
                    >
                      <Text style={{ color: tokens.colors.accent, fontSize: 11, fontWeight: '700' }}>
                        {t('accounts.activeBadge')}
                      </Text>
                    </View>
                  ) : null}
                </View>

                <Text style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
                  {account.serverUrl} · @{account.username}
                </Text>

                <View style={styles.metaRow}>
                  <Text style={{ color: tokens.colors.textMuted, fontSize: 11, fontWeight: '600' }}>
                    {account.role === 'admin' ? t('accounts.roleAdmin') : t('accounts.roleMember')}
                  </Text>
                  {account.pendingCount > 0 ? (
                    <View style={[styles.pendingBadge, { backgroundColor: tokens.colors.accent }]}>
                      <Text style={{ color: tokens.colors.accentContrast, fontSize: 11, fontWeight: '700' }}>
                        {t('accounts.pendingCount', { count: account.pendingCount })}
                      </Text>
                    </View>
                  ) : null}
                </View>
              </Pressable>

              <Pressable
                testID={`account-remove-trigger-${account.accountKey}`}
                accessibilityRole="button"
                onPress={() => setConfirmRemoveAccount(account)}
                style={styles.removeTrigger}
              >
                <Text style={{ color: tokens.colors.danger, fontSize: 12, fontWeight: '600' }}>
                  {t('accounts.removeAccount')}
                </Text>
              </Pressable>
            </LiquidGlassCard>
          );
        })}

        {confirmRemoveAccount ? (
          <LiquidGlassCard
            testID="account-remove-confirm-card"
            radius={tokens.radii.card}
            style={{ borderColor: tokens.colors.danger }}
            contentStyle={styles.confirmBody}
          >
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 15 }}>
              {t('accounts.removeConfirmTitle')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {t('accounts.removeConfirmBody', { account: confirmRemoveAccount.displayName })}
            </Text>
            <View style={styles.confirmRow}>
              <Pressable
                testID="account-remove-cancel"
                onPress={() => setConfirmRemoveAccount(null)}
                style={[styles.confirmBtn, { backgroundColor: tokens.colors.surfaceSubtle }]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                  {t('common.cancel')}
                </Text>
              </Pressable>
              <Pressable
                testID="account-remove-confirm"
                disabled={removingKey !== null}
                onPress={() => void handleConfirmRemove()}
                style={[styles.confirmBtn, { backgroundColor: tokens.colors.danger }]}
              >
                <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 13 }}>
                  {t('common.delete')}
                </Text>
              </Pressable>
            </View>
          </LiquidGlassCard>
        ) : null}

        <Pressable
          testID="accounts-add-button"
          accessibilityRole="button"
          onPress={onAddAccount}
          style={[
            styles.addButton,
            { backgroundColor: tokens.colors.accent, borderRadius: tokens.radii.pill },
          ]}
        >
          <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 15 }}>
            + {t('accounts.addAccount')}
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
  content: {
    paddingHorizontal: 18,
    paddingBottom: 32,
    gap: 12,
  },
  accountBody: {
    padding: 16,
    gap: 10,
  },
  accountMain: {
    gap: 4,
  },
  statusHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  statusDot: {
    width: 9,
    height: 9,
    borderRadius: 4.5,
  },
  activePill: {
    paddingHorizontal: 10,
    paddingVertical: 3,
    borderRadius: 999,
  },
  metaRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginTop: 4,
  },
  pendingBadge: {
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 999,
  },
  removeTrigger: {
    alignSelf: 'flex-start',
    paddingTop: 4,
  },
  confirmBody: {
    padding: 16,
    gap: 10,
  },
  confirmRow: {
    flexDirection: 'row',
    gap: 10,
  },
  confirmBtn: {
    flex: 1,
    height: 40,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  addButton: {
    height: 50,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 4,
  },
});
