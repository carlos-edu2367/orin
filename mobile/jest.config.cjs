'use strict';

/** @type {import('jest').Config} */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/tests'],
  testMatch: ['**/*.test.ts', '**/*.test.tsx'],
  transform: {
    '^.+\\.tsx?$': [
      'ts-jest',
      {
        tsconfig: '<rootDir>/tsconfig.json',
      },
    ],
  },
  moduleFileExtensions: ['ts', 'tsx', 'js', 'jsx', 'json'],
  setupFilesAfterEnv: ['<rootDir>/jest.setup.ts'],
  moduleNameMapper: {
    '^react-native$': '<rootDir>/tests/__mocks__/react-native.ts',
    '^@shopify/react-native-skia$': '<rootDir>/tests/__mocks__/shopify-skia.ts',
    '^react-native-reanimated$': '<rootDir>/tests/__mocks__/react-native-reanimated.ts',
    '^react-native-gesture-handler$': '<rootDir>/tests/__mocks__/react-native-gesture-handler.ts',
    '^react-native-safe-area-context$': '<rootDir>/tests/__mocks__/react-native-safe-area-context.ts',
    '^react-native-mmkv$': '<rootDir>/tests/__mocks__/react-native-mmkv.ts',
    '^expo-secure-store$': '<rootDir>/tests/__mocks__/expo-secure-store.ts',
    '^expo-haptics$': '<rootDir>/tests/__mocks__/expo-haptics.ts',
    '^expo-notifications$': '<rootDir>/tests/__mocks__/expo-notifications.ts',
    '^expo-camera$': '<rootDir>/tests/__mocks__/expo-camera.ts',
    '^expo-crypto$': '<rootDir>/tests/__mocks__/expo-crypto.ts',
    '^expo-file-system$': '<rootDir>/tests/__mocks__/expo-file-system.ts',
    '^expo-intent-launcher$': '<rootDir>/tests/__mocks__/expo-intent-launcher.ts',
    '^expo-image-picker$': '<rootDir>/tests/__mocks__/expo-image-picker.ts',
    '^expo-document-picker$': '<rootDir>/tests/__mocks__/expo-document-picker.ts',
  },
  clearMocks: true,
};
