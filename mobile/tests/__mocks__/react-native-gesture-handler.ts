import React from 'react';

export const GestureHandlerRootView = ({ children, ...props }: Record<string, unknown>) =>
  React.createElement('GestureHandlerRootView', props, children as React.ReactNode);

export const GestureDetector = ({ children }: { children?: React.ReactNode }) =>
  React.createElement(React.Fragment, null, children);

function createMockGesture() {
  const gesture: Record<string, unknown> = {};
  const chain = () => gesture;
  gesture.runOnJS = jest.fn(() => gesture);
  gesture.onBegin = chain;
  gesture.onUpdate = chain;
  gesture.onEnd = chain;
  gesture.onFinalize = chain;
  gesture.activeOffsetX = chain;
  gesture.failOffsetY = chain;
  return gesture;
}

export const Gesture = {
  Pan: () => createMockGesture(),
  Tap: () => createMockGesture(),
  LongPress: () => createMockGesture(),
  Simultaneous: (..._gestures: unknown[]) => createMockGesture(),
};
