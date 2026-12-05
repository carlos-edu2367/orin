import React from 'react';

export const SafeAreaProvider = ({ children }: { children?: React.ReactNode }) =>
  React.createElement(React.Fragment, null, children);

export const SafeAreaView = ({ children, ...props }: Record<string, unknown>) =>
  React.createElement('SafeAreaView', props, children as React.ReactNode);

export function useSafeAreaInsets(): {
  top: number;
  bottom: number;
  left: number;
  right: number;
} {
  return { top: 24, bottom: 16, left: 0, right: 0 };
}
