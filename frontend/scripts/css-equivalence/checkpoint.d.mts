export type ScreenValidationResult =
  | {
      valid: true
      stats: {
        combinations: number
        elementsCaptured: number
        pseudosCaptured: number
        uniqueStyles: number
      }
    }
  | {
      valid: false
      reason: string
    }

export function writeJsonAtomic(filePath: string, data: unknown, space?: number): void
export function validateScreenPayload(
  payload: unknown,
  expectedScreenId: string,
  expectedComboIds: string[],
): ScreenValidationResult
export function loadValidScreenCapture(
  filePath: string,
  expectedScreenId: string,
  expectedComboIds: string[],
): ScreenValidationResult
