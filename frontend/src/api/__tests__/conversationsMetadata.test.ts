import { describe, expect, it } from 'vitest'
import { parseConversation, parseConversationMessagesList } from '../conversations'

describe('parseConversationMessagesList metadata preservation', () => {
  it('preserves object metadata including proactive_actions, link_previews, and source_initiative_id', () => {
    const metadata = {
      source_initiative_id: 'init_42',
      link_previews: [
        {
          url: 'https://example.com/report',
          domain: 'example.com',
          title: 'Daily report',
        },
      ],
      proactive_actions: {
        action_group_id: 'grp_1',
        prompt: 'Proceed?',
        options: [{ id: 'yes', label: 'Yes', style: 'primary' }],
      },
    }

    const parsed = parseConversationMessagesList([
      {
        message_id: 'msg_1',
        sequence: 1,
        role: 'assistant',
        content: 'Found something useful.',
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
        turn_id: null,
        metadata,
      },
      {
        message_id: 'msg_2',
        sequence: 2,
        role: 'user',
        content: 'Thanks!',
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
        turn_id: 'turn_1',
      },
    ])

    expect(parsed[0].metadata).toEqual(metadata)
    expect(parsed[1].metadata).toBeUndefined()
  })

  it('parses JSON-encoded metadata_json and preserves metadata inside parseConversation', () => {
    const conv = parseConversation({
      conversation_id: 'conv_pulse_1',
      title: 'Pulse',
      state: 'completed',
      mode: 'pulse',
      permission_mode: 'ask_permissions',
      provider: 'anthropic',
      model_id: 'claude-sonnet-4-6',
      messages: [
        {
          message_id: 'msg_json_meta',
          role: 'assistant',
          content: 'Check this link.',
          status: 'completed',
          retryable: false,
          attachments: [],
          command: null,
          metadata_json: JSON.stringify({
            source_initiative_id: 'init_json',
            link_previews: [{ url: 'https://orin.dev', domain: 'orin.dev', title: 'Orin' }],
          }),
        },
      ],
      turns: [],
      activities: [],
      activity_cursor: '0',
      workspace: {},
    })

    expect(conv.messages[0].metadata).toEqual({
      source_initiative_id: 'init_json',
      link_previews: [{ url: 'https://orin.dev', domain: 'orin.dev', title: 'Orin' }],
    })
  })
})
