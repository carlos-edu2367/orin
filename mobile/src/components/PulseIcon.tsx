import React, { memo } from 'react';
import { StyleSheet, View } from 'react-native';

export type PulseIconName =
  | 'menu'
  | 'chat'
  | 'feed'
  | 'ideas'
  | 'goals'
  | 'files'
  | 'sliders'
  | 'plus'
  | 'more'
  | 'mic'
  | 'send'
  | 'arrowDown'
  | 'refresh'
  | 'link'
  | 'check'
  | 'heart'
  | 'users'
  | 'finance'
  | 'briefcase'
  | 'palette'
  | 'bolt'
  | 'folder'
  | 'document'
  | 'image'
  | 'audio'
  | 'video'
  | 'close'
  | 'spark'
  | 'code'
  | 'home'
  | 'calendar'
  | 'chart'
  | 'shield'
  | 'search'
  | 'news';

export interface PulseIconProps {
  readonly name: PulseIconName;
  readonly size?: number;
  readonly color: string;
  readonly strokeWidth?: number;
  readonly testID?: string;
}

/**
 * Pure React Native View geometric icon primitives (ZERO Skia Canvas, ZERO emojis).
 * Designed for 60fps FlatList scrolling on Android without GPU surface allocation per row.
 */
export const PulseIcon = memo(function PulseIcon({
  name,
  size = 20,
  color,
  strokeWidth = 1.8,
  testID,
}: PulseIconProps): React.ReactElement {
  const s = Math.max(12, size);
  const sw = Math.max(1.4, strokeWidth);
  const box = { width: s, height: s };

  switch (name) {
    case 'menu':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View style={{ width: s * 0.68, height: sw, borderRadius: sw, backgroundColor: color, marginBottom: s * 0.18 }} />
          <View style={{ width: s * 0.68, height: sw, borderRadius: sw, backgroundColor: color }} />
        </View>
      );

    case 'chat':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.82,
              height: s * 0.66,
              borderRadius: s * 0.24,
              borderBottomLeftRadius: s * 0.06,
              borderWidth: sw,
              borderColor: color,
              alignItems: 'center',
              justifyContent: 'center',
              flexDirection: 'row',
              gap: s * 0.08,
            }}
          >
            <View style={{ width: sw + 0.6, height: sw + 0.6, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: sw + 0.6, height: sw + 0.6, borderRadius: sw, backgroundColor: color }} />
          </View>
        </View>
      );

    case 'feed':
    case 'news':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.8,
              height: s * 0.78,
              borderRadius: s * 0.16,
              borderWidth: sw,
              borderColor: color,
              paddingHorizontal: s * 0.12,
              justifyContent: 'center',
              gap: s * 0.11,
            }}
          >
            <View style={{ width: '100%', height: sw, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: '78%', height: sw, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: '58%', height: sw, borderRadius: sw, backgroundColor: color }} />
          </View>
        </View>
      );

    case 'ideas':
    case 'spark':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.56,
              height: s * 0.56,
              borderRadius: s * 0.28,
              borderWidth: sw,
              borderColor: color,
            }}
          />
          <View
            style={{
              width: s * 0.28,
              height: sw,
              borderRadius: sw,
              backgroundColor: color,
              marginTop: s * 0.08,
            }}
          />
          <View
            style={{
              width: s * 0.18,
              height: sw,
              borderRadius: sw,
              backgroundColor: color,
              marginTop: s * 0.06,
            }}
          />
        </View>
      );

    case 'goals':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.82,
              height: s * 0.82,
              borderRadius: s * 0.41,
              borderWidth: sw,
              borderColor: color,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <View
              style={{
                width: s * 0.46,
                height: s * 0.46,
                borderRadius: s * 0.23,
                borderWidth: sw,
                borderColor: color,
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <View
                style={{
                  width: s * 0.16,
                  height: s * 0.16,
                  borderRadius: s * 0.08,
                  backgroundColor: color,
                }}
              />
            </View>
          </View>
        </View>
      );

    case 'files':
    case 'folder':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View style={{ width: s * 0.82, alignItems: 'flex-start' }}>
            <View
              style={{
                width: s * 0.36,
                height: s * 0.16,
                borderTopLeftRadius: s * 0.08,
                borderTopRightRadius: s * 0.08,
                borderWidth: sw,
                borderBottomWidth: 0,
                borderColor: color,
              }}
            />
            <View
              style={{
                width: s * 0.82,
                height: s * 0.56,
                borderRadius: s * 0.14,
                borderTopLeftRadius: 0,
                borderWidth: sw,
                borderColor: color,
              }}
            />
          </View>
        </View>
      );

    case 'sliders':
      return (
        <View testID={testID} style={[styles.center, box, { gap: s * 0.14 }]}>
          {[0.25, 0.72, 0.42].map((knobPos, idx) => (
            <View key={idx} style={{ width: s * 0.78, height: s * 0.18, justifyContent: 'center' }}>
              <View style={{ width: '100%', height: sw * 0.85, borderRadius: sw, backgroundColor: color, opacity: 0.7 }} />
              <View
                style={{
                  position: 'absolute',
                  left: s * 0.78 * knobPos - s * 0.09,
                  width: s * 0.18,
                  height: s * 0.18,
                  borderRadius: s * 0.09,
                  backgroundColor: color,
                }}
              />
            </View>
          ))}
        </View>
      );

    case 'plus':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View style={{ position: 'absolute', width: s * 0.62, height: sw, borderRadius: sw, backgroundColor: color }} />
          <View style={{ position: 'absolute', width: sw, height: s * 0.62, borderRadius: sw, backgroundColor: color }} />
        </View>
      );

    case 'close':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              position: 'absolute',
              width: s * 0.64,
              height: sw,
              borderRadius: sw,
              backgroundColor: color,
              transform: [{ rotate: '45deg' }],
            }}
          />
          <View
            style={{
              position: 'absolute',
              width: s * 0.64,
              height: sw,
              borderRadius: sw,
              backgroundColor: color,
              transform: [{ rotate: '-45deg' }],
            }}
          />
        </View>
      );

    case 'more':
      return (
        <View testID={testID} style={[styles.center, box, { gap: s * 0.14 }]}>
          <View style={{ width: sw + 1, height: sw + 1, borderRadius: sw, backgroundColor: color }} />
          <View style={{ width: sw + 1, height: sw + 1, borderRadius: sw, backgroundColor: color }} />
          <View style={{ width: sw + 1, height: sw + 1, borderRadius: sw, backgroundColor: color }} />
        </View>
      );

    case 'mic':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.34,
              height: s * 0.48,
              borderRadius: s * 0.17,
              borderWidth: sw,
              borderColor: color,
            }}
          />
          <View
            style={{
              width: s * 0.56,
              height: s * 0.24,
              borderBottomLeftRadius: s * 0.28,
              borderBottomRightRadius: s * 0.28,
              borderWidth: sw,
              borderTopWidth: 0,
              borderColor: color,
              marginTop: -s * 0.14,
            }}
          />
          <View style={{ width: sw, height: s * 0.14, backgroundColor: color }} />
        </View>
      );

    case 'send':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.36,
              height: s * 0.36,
              borderTopWidth: sw,
              borderRightWidth: sw,
              borderColor: color,
              transform: [{ rotate: '-45deg' }],
              marginTop: s * 0.08,
            }}
          />
          <View
            style={{
              width: sw,
              height: s * 0.52,
              borderRadius: sw,
              backgroundColor: color,
              marginTop: -s * 0.28,
            }}
          />
        </View>
      );

    case 'arrowDown':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: sw,
              height: s * 0.46,
              borderRadius: sw,
              backgroundColor: color,
              marginBottom: -s * 0.24,
            }}
          />
          <View
            style={{
              width: s * 0.36,
              height: s * 0.36,
              borderBottomWidth: sw,
              borderRightWidth: sw,
              borderColor: color,
              transform: [{ rotate: '45deg' }],
            }}
          />
        </View>
      );

    case 'refresh':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.68,
              height: s * 0.68,
              borderRadius: s * 0.34,
              borderWidth: sw,
              borderColor: color,
              borderTopColor: 'transparent',
              transform: [{ rotate: '35deg' }],
            }}
          />
          <View
            style={{
              position: 'absolute',
              top: s * 0.14,
              right: s * 0.16,
              width: s * 0.2,
              height: s * 0.2,
              borderTopWidth: sw,
              borderRightWidth: sw,
              borderColor: color,
            }}
          />
        </View>
      );

    case 'link':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.68,
              height: s * 0.34,
              borderRadius: s * 0.17,
              borderWidth: sw,
              borderColor: color,
              transform: [{ rotate: '-40deg' }],
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <View style={{ width: s * 0.26, height: sw * 0.85, backgroundColor: color }} />
          </View>
        </View>
      );

    case 'check':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.56,
              height: s * 0.3,
              borderLeftWidth: sw + 0.3,
              borderBottomWidth: sw + 0.3,
              borderColor: color,
              transform: [{ rotate: '-45deg' }, { translateY: -s * 0.06 }],
            }}
          />
        </View>
      );

    case 'heart':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.52,
              height: s * 0.52,
              borderBottomWidth: sw,
              borderRightWidth: sw,
              borderTopWidth: sw,
              borderLeftWidth: sw,
              borderColor: color,
              borderTopLeftRadius: s * 0.26,
              borderTopRightRadius: s * 0.26,
              borderBottomLeftRadius: s * 0.06,
              transform: [{ rotate: '45deg' }],
            }}
          />
        </View>
      );

    case 'users':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View style={{ flexDirection: 'row', gap: s * 0.1 }}>
            <View style={{ width: s * 0.28, height: s * 0.28, borderRadius: s * 0.14, borderWidth: sw, borderColor: color }} />
            <View style={{ width: s * 0.24, height: s * 0.24, borderRadius: s * 0.12, borderWidth: sw, borderColor: color, marginTop: s * 0.04 }} />
          </View>
          <View
            style={{
              width: s * 0.72,
              height: s * 0.26,
              borderTopLeftRadius: s * 0.22,
              borderTopRightRadius: s * 0.22,
              borderWidth: sw,
              borderBottomWidth: 0,
              borderColor: color,
              marginTop: s * 0.08,
            }}
          />
        </View>
      );

    case 'finance':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.78,
              height: s * 0.78,
              borderRadius: s * 0.39,
              borderWidth: sw,
              borderColor: color,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <View style={{ width: sw, height: s * 0.44, borderRadius: sw, backgroundColor: color }} />
            <View
              style={{
                position: 'absolute',
                width: s * 0.34,
                height: sw,
                borderRadius: sw,
                backgroundColor: color,
                transform: [{ translateY: -s * 0.08 }],
              }}
            />
            <View
              style={{
                position: 'absolute',
                width: s * 0.34,
                height: sw,
                borderRadius: sw,
                backgroundColor: color,
                transform: [{ translateY: s * 0.08 }],
              }}
            />
          </View>
        </View>
      );

    case 'briefcase':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.32,
              height: s * 0.14,
              borderTopLeftRadius: s * 0.07,
              borderTopRightRadius: s * 0.07,
              borderWidth: sw,
              borderBottomWidth: 0,
              borderColor: color,
            }}
          />
          <View
            style={{
              width: s * 0.78,
              height: s * 0.54,
              borderRadius: s * 0.12,
              borderWidth: sw,
              borderColor: color,
              justifyContent: 'center',
            }}
          >
            <View style={{ width: '100%', height: sw * 0.85, backgroundColor: color, opacity: 0.75 }} />
          </View>
        </View>
      );

    case 'palette':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.78,
              height: s * 0.78,
              borderRadius: s * 0.39,
              borderBottomRightRadius: s * 0.12,
              borderWidth: sw,
              borderColor: color,
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'center',
              gap: s * 0.09,
            }}
          >
            <View style={{ width: sw + 0.8, height: sw + 0.8, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: sw + 0.8, height: sw + 0.8, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: sw + 0.8, height: sw + 0.8, borderRadius: sw, backgroundColor: color }} />
          </View>
        </View>
      );

    case 'bolt':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.42,
              height: s * 0.42,
              borderTopWidth: sw,
              borderLeftWidth: sw,
              borderColor: color,
              transform: [{ skewX: '-22deg' }, { translateY: s * 0.06 }],
            }}
          />
          <View
            style={{
              width: s * 0.42,
              height: s * 0.42,
              borderBottomWidth: sw,
              borderRightWidth: sw,
              borderColor: color,
              transform: [{ skewX: '-22deg' }, { translateY: -s * 0.08 }],
            }}
          />
        </View>
      );

    case 'document':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.68,
              height: s * 0.82,
              borderRadius: s * 0.12,
              borderTopRightRadius: s * 0.24,
              borderWidth: sw,
              borderColor: color,
              paddingHorizontal: s * 0.1,
              justifyContent: 'center',
              gap: s * 0.1,
            }}
          >
            <View style={{ width: '100%', height: sw * 0.85, borderRadius: sw, backgroundColor: color }} />
            <View style={{ width: '75%', height: sw * 0.85, borderRadius: sw, backgroundColor: color }} />
          </View>
        </View>
      );

    case 'image':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.8,
              height: s * 0.68,
              borderRadius: s * 0.14,
              borderWidth: sw,
              borderColor: color,
              overflow: 'hidden',
              justifyContent: 'flex-end',
              alignItems: 'center',
            }}
          >
            <View
              style={{
                position: 'absolute',
                top: s * 0.1,
                left: s * 0.12,
                width: s * 0.14,
                height: s * 0.14,
                borderRadius: s * 0.07,
                backgroundColor: color,
              }}
            />
            <View
              style={{
                width: s * 0.44,
                height: s * 0.44,
                borderTopWidth: sw,
                borderLeftWidth: sw,
                borderColor: color,
                transform: [{ rotate: '45deg' }, { translateY: s * 0.22 }],
              }}
            />
          </View>
        </View>
      );

    case 'audio':
      return (
        <View testID={testID} style={[styles.center, box, { flexDirection: 'row', gap: s * 0.1 }]}>
          {[0.32, 0.72, 0.5, 0.82, 0.36].map((h, idx) => (
            <View
              key={idx}
              style={{
                width: sw,
                height: s * h,
                borderRadius: sw,
                backgroundColor: color,
              }}
            />
          ))}
        </View>
      );

    case 'video':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.82,
              height: s * 0.62,
              borderRadius: s * 0.14,
              borderWidth: sw,
              borderColor: color,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <View
              style={{
                width: 0,
                height: 0,
                borderTopWidth: s * 0.13,
                borderBottomWidth: s * 0.13,
                borderLeftWidth: s * 0.22,
                borderTopColor: 'transparent',
                borderBottomColor: 'transparent',
                borderLeftColor: color,
                marginLeft: s * 0.04,
              }}
            />
          </View>
        </View>
      );

    case 'code':
      return (
        <View testID={testID} style={[styles.center, box, { flexDirection: 'row', gap: s * 0.18 }]}>
          <View
            style={{
              width: s * 0.26,
              height: s * 0.26,
              borderLeftWidth: sw,
              borderBottomWidth: sw,
              borderColor: color,
              transform: [{ rotate: '45deg' }],
            }}
          />
          <View
            style={{
              width: s * 0.26,
              height: s * 0.26,
              borderRightWidth: sw,
              borderTopWidth: sw,
              borderColor: color,
              transform: [{ rotate: '45deg' }],
            }}
          />
        </View>
      );

    case 'home':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.44,
              height: s * 0.44,
              borderTopWidth: sw,
              borderLeftWidth: sw,
              borderColor: color,
              transform: [{ rotate: '45deg' }],
              marginBottom: -s * 0.22,
            }}
          />
          <View
            style={{
              width: s * 0.6,
              height: s * 0.4,
              borderWidth: sw,
              borderTopWidth: 0,
              borderBottomLeftRadius: s * 0.08,
              borderBottomRightRadius: s * 0.08,
              borderColor: color,
            }}
          />
        </View>
      );

    case 'calendar':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.78,
              height: s * 0.72,
              borderRadius: s * 0.14,
              borderWidth: sw,
              borderColor: color,
              overflow: 'hidden',
            }}
          >
            <View style={{ width: '100%', height: s * 0.2, borderBottomWidth: sw, borderBottomColor: color }} />
          </View>
        </View>
      );

    case 'chart':
      return (
        <View testID={testID} style={[styles.center, box, { flexDirection: 'row', alignItems: 'flex-end', gap: s * 0.11, paddingBottom: s * 0.16 }]}>
          {[0.32, 0.56, 0.76].map((h, idx) => (
            <View
              key={idx}
              style={{
                width: s * 0.15,
                height: s * h,
                borderRadius: s * 0.05,
                backgroundColor: color,
              }}
            />
          ))}
        </View>
      );

    case 'shield':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.66,
              height: s * 0.76,
              borderTopLeftRadius: s * 0.12,
              borderTopRightRadius: s * 0.12,
              borderBottomLeftRadius: s * 0.34,
              borderBottomRightRadius: s * 0.34,
              borderWidth: sw,
              borderColor: color,
            }}
          />
        </View>
      );

    case 'search':
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View
            style={{
              width: s * 0.56,
              height: s * 0.56,
              borderRadius: s * 0.28,
              borderWidth: sw,
              borderColor: color,
              transform: [{ translateX: -s * 0.06 }, { translateY: -s * 0.06 }],
            }}
          />
          <View
            style={{
              position: 'absolute',
              right: s * 0.16,
              bottom: s * 0.16,
              width: s * 0.26,
              height: sw,
              borderRadius: sw,
              backgroundColor: color,
              transform: [{ rotate: '45deg' }],
            }}
          />
        </View>
      );

    default:
      return (
        <View testID={testID} style={[styles.center, box]}>
          <View style={{ width: s * 0.5, height: s * 0.5, borderRadius: s * 0.25, borderWidth: sw, borderColor: color }} />
        </View>
      );
  }
});

const styles = StyleSheet.create({
  center: {
    alignItems: 'center',
    justifyContent: 'center',
  },
});
