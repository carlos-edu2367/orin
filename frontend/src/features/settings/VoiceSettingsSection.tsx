import type { ApiClient } from '../../api/client'
import { VoiceConfigPanel } from '../voice/VoiceConfigPanel'
import { SettingsSection } from './SettingsSection'

export type VoiceSettingsSectionProps = {
  client?: ApiClient
}

export function VoiceSettingsSection({ client }: VoiceSettingsSectionProps) {
  return (
    <SettingsSection
      eyebrow="VOZ / ÁUDIO"
      title="Voz"
      lede="Escolha como o Orin ouve e fala com você nas conversas por voz e no ditado."
    >
      <div className="voice-settings-section" data-testid="settings-voice-section">
        <VoiceConfigPanel mode="settings" client={client} />
      </div>
    </SettingsSection>
  )
}
