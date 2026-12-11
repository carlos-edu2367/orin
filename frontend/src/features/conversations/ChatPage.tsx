import { useParams } from 'react-router-dom'
import {
  ConversationPane,
  buildAssistantSpeech,
  spokenSummaryOf,
  type ConversationActivityEvent,
} from './ConversationPane'

/**
 * Full-page route wrapper around `ConversationPane`.
 */
export function ChatPage() {
  const { conversationId = '', projectId } = useParams()
  return (
    <ConversationPane
      conversationId={conversationId}
      projectId={projectId ?? null}
      variant="page"
    />
  )
}

export { buildAssistantSpeech, spokenSummaryOf }
export type { ConversationActivityEvent }
