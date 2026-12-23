import { useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { chatApi, type ChatTurn, type ChatTurnContext, type FavoriteAnswer } from './chatApi'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { refreshChatSavedPlaces } from './favoriteInteraction'

type References = Omit<ChatTurnContext, 'input_id'>
export type PreferenceInteraction = Pick<ChatTurnContext, 'travel_preference_action' | 'travel_preference_answer' | 'trip_preference_suggestion_answer' | 'next_trip_answer'>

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

  function prepare(text: string, id?: string, favorite?: FavoriteAnswer, revision?: number, preference?: PreferenceInteraction) {
    const key = JSON.stringify([userId, id, favorite, revision, preference])
    if (retry.current?.key === key && retry.current.text === text) return retry.current.context
    const local = contexts.current.get(userId + '/' + (id ?? ''))
    const saved = conversation.data?.conversation_id === id ? conversation.data?.turn_context : null
    const refs = (saved?.expected_revision ?? -1) >= (local?.expected_revision ?? -1) ? saved : local
    const context = preference
      ? { input_id: crypto.randomUUID(), ...preference, expected_revision: revision }
      : favorite
      ? { input_id: crypto.randomUUID(), favorite_answer: favorite, expected_revision: revision }
      : { input_id: crypto.randomUUID(), ...refs }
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
  async function send(text: string, id?: string, favorite?: FavoriteAnswer, revision?: number, preference?: PreferenceInteraction) {
    const context = prepare(text, id, favorite, revision, preference)
    try {
      const message = await chatApi.send(text, id, context)
      accept(message)
      refreshChatSavedPlaces(client, userId, message)
      if (message.travel_preferences_changed && useAuthStore.getState().user?.id === userId) void useAuthStore.getState().refreshProfile()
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
