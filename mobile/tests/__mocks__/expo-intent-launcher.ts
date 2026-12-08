export const ActivityAction = {
  APPLICATION_DETAILS_SETTINGS: 'android.settings.APPLICATION_DETAILS_SETTINGS',
} as const;

export const ResultCode = {
  Success: -1,
  Canceled: 0,
  FirstUser: 1,
} as const;

export const startActivityAsync = jest.fn(async () => ({
  resultCode: ResultCode.Success,
}));
