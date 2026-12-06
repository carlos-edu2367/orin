export const getDocumentAsync = jest.fn(async () => ({
  canceled: false,
  assets: [
    {
      uri: 'file:///cache/report.pdf',
      name: 'report.pdf',
      mimeType: 'application/pdf',
      size: 16384,
    },
  ],
}));
