import React from 'react';

const AnimatedView = ({ children, ...props }: Record<string, unknown>) =>
  React.createElement('AnimatedView', props, children as React.ReactNode);

export function useSharedValue<T>(initialValue: T): { value: T } {
  return { value: initialValue };
}

export function useAnimatedStyle<T extends Record<string, unknown>>(updater: () => T): T {
  return updater();
}

export function useDerivedValue<T>(updater: () => T): { value: T } {
  return { value: updater() };
}

export function withDelay<T>(_delayMs: number, value: T): T {
  return value;
}

export function withSpring<T>(value: T): T {
  return value;
}

export function withTiming<T>(value: T): T {
  return value;
}

export function withRepeat<T>(value: T): T {
  return value;
}

export function withSequence<T>(...values: T[]): T {
  return values[values.length - 1];
}

export const Easing = {
  linear: (t: number) => t,
  ease: (t: number) => t,
  inOut: (fn: (t: number) => number) => fn,
};

const Animated = {
  View: AnimatedView,
};

export default Animated;
