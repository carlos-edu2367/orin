import React from 'react';

export const CameraView = ({ children, ...props }: Record<string, unknown>) =>
  React.createElement('CameraView', props, children as React.ReactNode);

export function useCameraPermissions(): [
  { granted: boolean; status: string },
  () => Promise<{ granted: boolean; status: string }>,
] {
  return [{ granted: true, status: 'granted' }, async () => ({ granted: true, status: 'granted' })];
}
