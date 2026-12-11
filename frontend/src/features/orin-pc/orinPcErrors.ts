import { ApiError } from '../../api/errors'
import type { OrinPcErrorInfo } from '../../api/orinPc'
import type { TranslateFn, TranslationKey } from '../../i18n'

const ORIN_PC_ERROR_KEY_BY_CODE: Readonly<Record<string, TranslationKey>> = {
  networking_mirrored: 'orinPc.errors.networking_mirrored',
  csrf_required: 'orinPc.errors.csrf_required',
  not_installed: 'orinPc.errors.not_installed',
  already_installed: 'orinPc.errors.already_installed',
  already_installing: 'orinPc.errors.already_installing',
  not_running: 'orinPc.errors.not_running',
  installing: 'orinPc.errors.installing',
  starting: 'orinPc.errors.starting',
  stopping: 'orinPc.errors.stopping',
  uninstalling: 'orinPc.errors.uninstalling',
  install_timeout: 'orinPc.errors.install_timeout',
  install_cancelled: 'orinPc.errors.install_cancelled',
  install_cancelling: 'orinPc.errors.install_cancelling',
  install_incomplete: 'orinPc.errors.install_incomplete',
  install_failed: 'orinPc.errors.install_failed',
  provision_failed: 'orinPc.errors.provision_failed',
  provision_version_failed: 'orinPc.errors.provision_version_failed',
  wsl_install_failed: 'orinPc.errors.wsl_install_failed',
  wsl_exec_failed: 'orinPc.errors.wsl_exec_failed',
  wsl_conf_restore_failed: 'orinPc.errors.wsl_conf_restore_failed',
  x11_dir_failed: 'orinPc.errors.x11_dir_failed',
  owner_marker_failed: 'orinPc.errors.owner_marker_failed',
  staging_failed: 'orinPc.errors.staging_failed',
  assets_missing: 'orinPc.errors.assets_missing',
  distro_unrecognized: 'orinPc.errors.distro_unrecognized',
  distro_not_owned: 'orinPc.errors.distro_not_owned',
  invalid_password: 'orinPc.errors.invalid_password',
  password_too_short: 'orinPc.errors.password_too_short',
  password_too_long: 'orinPc.errors.password_too_long',
  password_update_failed: 'orinPc.errors.password_update_failed',
  invalid_confirmation: 'orinPc.errors.invalid_confirmation',
  too_many_viewers: 'orinPc.errors.too_many_viewers',
  orin_pc_unavailable: 'orinPc.errors.orin_pc_unavailable',
  wsl_missing: 'orinPc.errors.wsl_missing',
  wsl_outdated: 'orinPc.errors.wsl_outdated',
  wsl_timeout: 'orinPc.errors.wsl_timeout',
  wsl_unavailable: 'orinPc.errors.wsl_unavailable',
  start_failed: 'orinPc.errors.start_failed',
  stop_failed: 'orinPc.errors.stop_failed',
  uninstall_failed: 'orinPc.errors.uninstall_failed',
  not_windows: 'orinPc.errors.not_windows',
  server_mode: 'orinPc.errors.server_mode',
  operation_in_progress: 'orinPc.errors.operation_in_progress',
}

export function translateOrinPcErrorCode(
  code: string | null | undefined,
  t: TranslateFn,
): string | null {
  if (!code) return null
  const normalized = code.trim().toLowerCase()
  const key = ORIN_PC_ERROR_KEY_BY_CODE[normalized]
  return key ? t(key) : null
}

export function formatOrinPcErrorInfo(
  error: OrinPcErrorInfo | null | undefined,
  t: TranslateFn,
): string {
  const translated = translateOrinPcErrorCode(error?.code, t)
  if (translated) return translated
  return error?.message || t('orinPc.errorState.fallbackMessage')
}

export function formatOrinPcApiError(
  caught: unknown,
  t: TranslateFn,
  fallbackKey: TranslationKey = 'common.errors.generic',
): string {
  if (caught instanceof ApiError) {
    const translated = translateOrinPcErrorCode(caught.code, t)
    if (translated) return translated
    if (caught.serverMessage) return caught.serverMessage
  }
  return t(fallbackKey)
}
