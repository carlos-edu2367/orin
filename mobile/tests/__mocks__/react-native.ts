import React from 'react';

function createHostComponent(name: string) {
  const Component = ({ children, ...props }: Record<string, unknown>) =>
    React.createElement(name, props, children as React.ReactNode);
  Component.displayName = name;
  return Component;
}

export const View = createHostComponent('View');
export const Text = createHostComponent('Text');
export const TextInput = createHostComponent('TextInput');
export const Pressable = createHostComponent('Pressable');
export const TouchableOpacity = createHostComponent('TouchableOpacity');
export const ScrollView = createHostComponent('ScrollView');
export const SafeAreaView = createHostComponent('SafeAreaView');
export const Modal = ({
  visible = true,
  children,
  ...props
}: {
  visible?: boolean;
  children?: React.ReactNode;
  [key: string]: unknown;
}) => (visible ? React.createElement('Modal', props, children) : null);
export const Switch = createHostComponent('Switch');
export const ActivityIndicator = createHostComponent('ActivityIndicator');
export const KeyboardAvoidingView = createHostComponent('KeyboardAvoidingView');
export const Image = createHostComponent('Image');
export const StatusBar = createHostComponent('StatusBar');

export const __flatListScrollToEndCalls: Array<{ animated?: boolean }> = [];

export function __resetFlatListScrollCalls(): void {
  __flatListScrollToEndCalls.length = 0;
}

interface MockFlatListProps {
  data?: readonly any[] | null;
  renderItem?: (info: { item: any; index: number }) => React.ReactElement | null;
  keyExtractor?: (item: any, index: number) => string;
  ListHeaderComponent?: React.ReactNode | React.ComponentType;
  ListFooterComponent?: React.ReactNode | React.ComponentType;
  ListEmptyComponent?: React.ReactNode | React.ComponentType;
  [key: string]: any;
}

export const FlatList = React.forwardRef<
  { scrollToEnd: (opts?: { animated?: boolean }) => void },
  MockFlatListProps
>(function FlatList(
  {
    data = [],
    renderItem,
    keyExtractor,
    ListHeaderComponent,
    ListFooterComponent,
    ListEmptyComponent,
    ...props
  },
  ref,
): React.ReactElement {
  React.useImperativeHandle(
    ref,
    () => ({
      scrollToEnd: (opts?: { animated?: boolean }) => {
        __flatListScrollToEndCalls.push(opts ?? {});
      },
    }),
    [],
  );
  const items = Array.isArray(data) ? data : [];
  const renderSlot = (slot?: React.ReactNode | React.ComponentType) => {
    if (!slot) return null;
    if (typeof slot === 'function') {
      const Comp = slot as React.ComponentType;
      return React.createElement(Comp);
    }
    return slot;
  };
  return React.createElement(
    'FlatList',
    { ...props, data },
    renderSlot(ListHeaderComponent),
    items.length === 0
      ? renderSlot(ListEmptyComponent)
      : items.map((item, index) => {
          const key = keyExtractor ? keyExtractor(item, index) : String(index);
          return React.createElement(
            React.Fragment,
            { key },
            renderItem ? renderItem({ item, index }) : null,
          );
        }),
    renderSlot(ListFooterComponent),
  );
});

export const StyleSheet = {
  create: <T extends Record<string, unknown>>(styles: T): T => styles,
  flatten: (style: unknown): Record<string, unknown> => {
    if (!style) return {};
    if (Array.isArray(style)) {
      return Object.assign({}, ...style.map((item) => StyleSheet.flatten(item)));
    }
    return typeof style === 'object' ? (style as Record<string, unknown>) : {};
  },
  hairlineWidth: 1,
  absoluteFillObject: {
    position: 'absolute',
    left: 0,
    right: 0,
    top: 0,
    bottom: 0,
  },
};

export const Platform = {
  OS: 'android' as const,
  Version: 34,
  select: <T,>(spec: { android?: T; ios?: T; default?: T }): T | undefined =>
    spec.android !== undefined ? spec.android : spec.default,
};

export type AppStateStatus = 'active' | 'background' | 'inactive' | 'unknown' | 'extension';

const appStateListeners = new Set<(state: AppStateStatus) => void>();

export const AppState = {
  currentState: 'active' as AppStateStatus,
  addEventListener: (_type: 'change', listener: (state: AppStateStatus) => void) => {
    appStateListeners.add(listener);
    return {
      remove: () => {
        appStateListeners.delete(listener);
      },
    };
  },
  __emit: (nextState: AppStateStatus) => {
    AppState.currentState = nextState;
    for (const listener of appStateListeners) {
      listener(nextState);
    }
  },
};

let mockColorScheme: 'light' | 'dark' | null = 'dark';

export function useColorScheme(): 'light' | 'dark' | null {
  return mockColorScheme;
}

export function __setMockColorScheme(scheme: 'light' | 'dark' | null): void {
  mockColorScheme = scheme;
}

export const Dimensions = {
  get: () => ({ width: 390, height: 844, scale: 3, fontScale: 1 }),
  addEventListener: () => ({ remove: () => undefined }),
};

export const Linking = {
  openURL: jest.fn(async () => true),
  openSettings: jest.fn(async () => undefined),
  canOpenURL: jest.fn(async () => true),
  getInitialURL: jest.fn(async () => null),
  addEventListener: jest.fn(() => ({ remove: () => undefined })),
};

export const BackHandler = {
  addEventListener: jest.fn(() => ({ remove: jest.fn() })),
};

export const Keyboard = {
  dismiss: jest.fn(),
  addListener: jest.fn(() => ({ remove: jest.fn() })),
};

export const Alert = {
  alert: jest.fn(),
};
