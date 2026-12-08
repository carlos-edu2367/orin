export const documentDirectory = 'file:///mock/documents/';
export const cacheDirectory = 'file:///mock/cache/';

export const EncodingType = {
  UTF8: 'utf8',
  Base64: 'base64',
} as const;

export const downloadAsync = jest.fn(async (_uri: string, fileUri: string) => ({
  uri: fileUri,
  status: 200,
  headers: {},
}));

export const readAsStringAsync = jest.fn(async () => 'bW9jay1hcGstYnl0ZXM=');

export const getInfoAsync = jest.fn(async (fileUri: string) => ({
  exists: true,
  uri: fileUri,
  size: 1024,
  isDirectory: false,
}));

export const deleteAsync = jest.fn(async () => undefined);

export const makeDirectoryAsync = jest.fn(async () => undefined);

export const getContentUriAsync = jest.fn(async (uri: string) =>
  uri.replace(/^file:\/\//, 'content://dev.orin.pulse.fileprovider/cache/'),
);
