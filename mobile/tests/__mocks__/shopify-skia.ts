import React from 'react';

function createSkiaComponent(name: string) {
  const Comp = ({ children, ...props }: Record<string, unknown>) =>
    React.createElement(name, props, children as React.ReactNode);
  Comp.displayName = name;
  return Comp;
}

export const Canvas = createSkiaComponent('SkiaCanvas');
export const Group = createSkiaComponent('SkiaGroup');
export const Path = createSkiaComponent('SkiaPath');
export const Circle = createSkiaComponent('SkiaCircle');
export const RoundedRect = createSkiaComponent('SkiaRoundedRect');
export const Rect = createSkiaComponent('SkiaRect');
export const Fill = createSkiaComponent('SkiaFill');
export const Shader = createSkiaComponent('SkiaShader');
export const LinearGradient = createSkiaComponent('SkiaLinearGradient');
export const RadialGradient = createSkiaComponent('SkiaRadialGradient');
export const Paint = createSkiaComponent('SkiaPaint');
export const Shadow = createSkiaComponent('SkiaShadow');
export const BlurMask = createSkiaComponent('SkiaBlurMask');

export function vec(x: number, y: number): { x: number; y: number } {
  return { x, y };
}

export const Skia = {
  RuntimeEffect: {
    Make: jest.fn((source: string) => ({
      source: () => source,
      makeShader: jest.fn(() => ({})),
    })),
  },
  Path: {
    MakeFromSVGString: jest.fn((svg: string) => ({
      toSVGString: () => svg,
    })),
  },
};
