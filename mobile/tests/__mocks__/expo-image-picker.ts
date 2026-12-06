export const requestCameraPermissionsAsync = jest.fn(async () => ({
  status: 'granted',
  granted: true,
  canAskAgain: true,
}));

export const requestMediaLibraryPermissionsAsync = jest.fn(async () => ({
  status: 'granted',
  granted: true,
  canAskAgain: true,
}));

export const launchCameraAsync = jest.fn(async () => ({
  canceled: false,
  assets: [
    {
      uri: 'file:///cache/photo_01.jpg',
      fileName: 'photo_01.jpg',
      mimeType: 'image/jpeg',
      fileSize: 4096,
    },
  ],
}));

export const launchImageLibraryAsync = jest.fn(async () => ({
  canceled: false,
  assets: [
    {
      uri: 'file:///cache/gallery_01.png',
      fileName: 'gallery_01.png',
      mimeType: 'image/png',
      fileSize: 8192,
    },
  ],
}));
