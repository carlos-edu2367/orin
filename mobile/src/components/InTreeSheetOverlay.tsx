import React, { useEffect } from 'react';
import {
  BackHandler,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  StyleSheet,
  View,
  type StyleProp,
  type ViewStyle,
} from 'react-native';

export interface InTreeSheetOverlayProps {
  readonly visible: boolean;
  readonly onClose: () => void;
  readonly closeLabel: string;
  readonly children: React.ReactNode;
  readonly testID?: string;
  readonly backdropTestID?: string;
  readonly align?: 'bottom' | 'center' | 'full';
  readonly keyboardAvoiding?: boolean;
  readonly contentStyle?: StyleProp<ViewStyle>;
}

/**
 * In-tree overlay replacing native React Native `<Modal>` (which freezes/conflicts
 * with Android RN 0.76 Fabric + Skia). Handles Android hardware Back and accessibility.
 */
export function InTreeSheetOverlay({
  visible,
  onClose,
  closeLabel,
  children,
  testID,
  backdropTestID,
  align = 'bottom',
  keyboardAvoiding = false,
  contentStyle,
}: InTreeSheetOverlayProps): React.ReactElement | null {
  useEffect(() => {
    if (!visible || typeof BackHandler?.addEventListener !== 'function') {
      return undefined;
    }
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      onClose();
      return true;
    });
    return () => {
      sub?.remove?.();
    };
  }, [onClose, visible]);

  if (!visible) return null;

  const containerAlignStyle =
    align === 'full'
      ? styles.alignFull
      : align === 'center'
        ? styles.alignCenter
        : styles.alignBottom;

  const inner = (
    <View
      testID={testID}
      accessibilityViewIsModal
      style={[styles.overlayRoot, containerAlignStyle]}
    >
      {align !== 'full' ? (
        <Pressable
          testID={backdropTestID}
          accessibilityRole="button"
          accessibilityLabel={closeLabel}
          onPress={onClose}
          style={styles.backdrop}
        />
      ) : null}
      <View style={[styles.contentWrap, align === 'full' ? styles.contentFull : null, contentStyle]}>
        {children}
      </View>
    </View>
  );

  if (keyboardAvoiding) {
    return (
      <KeyboardAvoidingView
        behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
        style={styles.keyboardRoot}
      >
        {inner}
      </KeyboardAvoidingView>
    );
  }

  return inner;
}

const styles = StyleSheet.create({
  keyboardRoot: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 60,
  },
  overlayRoot: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 60,
  },
  alignBottom: {
    justifyContent: 'flex-end',
  },
  alignCenter: {
    justifyContent: 'center',
    paddingHorizontal: 18,
  },
  alignFull: {
    justifyContent: 'flex-start',
  },
  backdrop: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: 'rgba(6, 8, 14, 0.56)',
  },
  contentWrap: {
    zIndex: 2,
  },
  contentFull: {
    flex: 1,
  },
});
