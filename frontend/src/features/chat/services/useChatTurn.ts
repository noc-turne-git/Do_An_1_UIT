import { useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { chatApi, type ChatTurn, type ChatTurnContext } from './chatApi'

type References = Omit<ChatTurnContext, 'input_id'>

// Both chat surfaces restore the server snapshot. A retry reuses the entire original envelope.
export function useChatTurn(userId: string, conversationId?: string) {
  const client = useQueryClient()
  const contexts = useRef(new Map<string, References>())
  const retry = useRef<{ key: string; text: string; context: ChatTurnContext } | null>(null)
  const conversation = useQuery({
    queryKey: ['chat', 'conversation', userId, conversationId],
    queryFn: () => chatApi.conversation(conversationId!),
    enabled: !!conversationId,
    retry: false,
  })

  function prepare(text: string, id?: string) {
    const key = userId + '/' + (id ?? '')
    if (retry.current?.key === key && retry.current.text === text) return retry.current.context
    const local = contexts.current.get(key)
    const saved = conversation.data?.conversation_id === id ? conversation.data?.turn_context : null
    const refs = (saved?.expected_revision ?? -1) >= (local?.expected_revision ?? -1) ? saved : local
    const context = { input_id: crypto.randomUUID(), ...refs }
    retry.current = { key, text, context }
    return context
  }

  function accept(message: ChatTurn) {
    retry.current = null
    contexts.current.set(userId + '/' + message.conversation_id, {
      workflow_id: message.workflow_id ?? undefined,
      episode_id: message.episode_id ?? undefined,
      question_id: message.questions.find(q => q.status === 'open')?.question_id ?? undefined,
      expected_revision: message.revision,
      expected_input_revision: message.input_revision ?? undefined,
      expected_transitions: message.transitions ?? undefined,
    })
  }
  async function send(text: string, id?: string) {
    const context = prepare(text, id)
    try {
      const message = await chatApi.send(text, id, context)
      accept(message)
      return message
    } catch (error) {
      // A confirmed stale turn needs fresh references. Timeouts retry the original receipt.
      if (error instanceof Error && 'status' in error && error.status === 409) {
        retry.current = null
        if (id) {
          await Promise.all(['conversation', 'messages'].map(resource =>
            client.invalidateQueries({ queryKey: ['chat', resource, userId, id] })))
        }
      }
      throw error
    }
  }
  return { conversation, send }
}
