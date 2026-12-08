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

export const readDirectoryAsync = jest.fn(async (): Promise<string[]> => []);

export const createDownloadResumable = jest.fn(
  (
    uri: string,
    fileUri: string,
    _options?: Record<string, unknown>,
    callback?: (progress: { totalBytesWritten: number; totalBytesExpectedToWrite: number }) => void,
  ) => ({
    downloadAsync: async () => {
      callback?.({ totalBytesWritten: 1024, totalBytesExpectedToWrite: 1024 });
      return downloadAsync(uri, fileUri);
    },
  }),
);

export const getContentUriAsync = jest.fn(async (uri: string) =>
  uri.replace(/^file:\/\/\//, 'content://dev.orin.pulse.FileSystemFileProvider/'),
);
