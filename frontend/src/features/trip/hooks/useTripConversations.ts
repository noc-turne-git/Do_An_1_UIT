import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { useChatTurn, type PreferenceInteraction } from '../../chat/services/useChatTurn'
import { chatApi, type ChatMessage, type ConversationSummary, type FavoriteAnswer, type FavoriteCard } from '../../chat/services/chatApi'
import { favoriteLabels } from '../../chat/services/favoriteInteraction'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { workspaceRequest } from '../../itinerary/services/workspaceService'
import { sessionDraftKey, useSessionDraft } from '../../../hooks/useSessionDraft'

export function useTripConversations(tripId: string, userId: string, enabled: boolean) {
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const [draftValue, setDraft] = useSessionDraft(sessionDraftKey(userId, 'trip-chat', tripId), '')
  const draft = typeof draftValue === 'string' ? draftValue : ''
  const [error, setError] = useState('')
  const [preferenceRetry, setPreferenceRetry] = useState<{ interaction: PreferenceInteraction; revision: number; chatId: string } | null>(null)
  const [sending, setSending] = useState(false)
  const [pendingMessage, setPendingMessage] = useState<ChatMessage | null>(null)
  const sendingRef = useRef(false)
  const key = ['chat', 'conversations', userId]
  const list = useQuery({
    queryKey: [...key, tripId],
    enabled,
    queryFn: ({ signal }) => workspaceRequest<ConversationSummary[]>('/chat/conversations?trip_id=' + tripId, { signal }),
  })
  const mainKey = 'mainChat:' + tripId
  const chosen = useAuthStore((state) => state.preferences?.[mainKey])
  const mainId = list.data?.find((row) => row.conversation_id === chosen)?.conversation_id
    ?? (list.data?.length === 1 ? list.data[0].conversation_id : undefined)
  async function setMainChat(id: string) {
    try {
      await useAuthStore.getState().savePreferences({ [mainKey]: id })
      setError('')
    } catch {
      setError('Could not save your main chat.')
    }
  }
  const chats = (list.data ?? []).map((row) => ({
    id: row.conversation_id, main: mainId === row.conversation_id, name: row.title || 'Untitled chat',
    updated: row.updated_at ? new Date(row.updated_at).toLocaleDateString() : '',
  }))
  const selected = chats.find((item) => item.id === params.get('chatId'))
  const chatId = selected?.id
  const { conversation, send } = useChatTurn(userId, chatId)
  const history = useQuery({
    queryKey: ['chat', 'messages', userId, chatId],
    queryFn: () => chatApi.history(chatId!),
    enabled: !!chatId,
  })
  function selectChat(id?: string) {
    const next = new URLSearchParams(params)
    if (id) next.set('chatId', id)
    else next.delete('chatId')
    setParams(next, { replace: true })
  }
  function openChat(id?: string) {
    selectChat(id)
    setDraft('')
    setError('')
    setPreferenceRetry(null)
  }
  const change = useMutation({
    mutationFn: ({ id, title }: { id: string; title?: string }) =>
      workspaceRequest('/chat/conversations/' + id, title === undefined
        ? { method: 'DELETE' } : { method: 'PATCH', body: JSON.stringify({ title }) }),
    onSuccess: (_, { id, title }) => {
      if (title === undefined) {
        client.removeQueries({ queryKey: ['chat', 'messages', userId, id] })
      }
      void client.invalidateQueries({ queryKey: key })
    },
  })
  const loading = list.isPending || (!!chatId && (history.isPending || conversation.isLoading))
  const canSubmit = enabled && !loading && !conversation.isError && !sending && !!draft.trim()
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSubmit || sendingRef.current) return
    await sendMessage(draft.trim())
  }
  async function answerFavorite(card: FavoriteCard, decision: FavoriteAnswer['decision']) {
    if (!enabled || !chatId || sendingRef.current || useAuthStore.getState().user?.id !== userId) return
    await sendMessage(decision === 'cancel' ? 'Hủy thao tác' : favoriteLabels[card.action],
      { confirmation_id: card.confirmation_id, decision }, card.revision)
  }
  async function answerPreference(interaction: PreferenceInteraction, revision: number) {
    if (!enabled || !chatId || sendingRef.current || useAuthStore.getState().user?.id !== userId) return
    await sendMessage('Travel preferences', undefined, revision, interaction)
  }
  async function sendMessage(text: string, favorite?: FavoriteAnswer, revision?: number, preference?: PreferenceInteraction) {
    const preferenceCardInput = Boolean(preference?.travel_preference_action || preference?.travel_preference_answer)
    sendingRef.current = true
    if (!favorite && !preference) setDraft('')
    setSending(true)
    setError('')
    let id = chatId
    try {
      if (!id) {
        const row = await workspaceRequest<ConversationSummary>('/chat/conversations', {
          method: 'POST', body: JSON.stringify({ trip_id: tripId, title: text.slice(0, 120) }),
        })
        id = row.conversation_id
        client.setQueryData<ConversationSummary[]>([...key, tripId], (rows = []) => [row, ...rows.filter(existing => existing.conversation_id !== row.conversation_id)])
        selectChat(id)
      }
      if (!preferenceCardInput) {
        setPendingMessage({
          message_id: `pending-${crypto.randomUUID()}`,
          conversation_id: id,
          role: 'user',
          content: text,
          created_at: new Date().toISOString(),
        })
      }
      const message = await send(text, id, favorite, revision, preference)
      setPreferenceRetry(null)
      const messagesKey = ['chat', 'messages', userId, id]
      await client.cancelQueries({ queryKey: messagesKey, exact: true })
      const turn = [...(preferenceCardInput ? [] : [message]), message.assistant, ...(message.trip_summary ? [message.trip_summary] : [])]
      client.setQueryData<ChatMessage[]>(messagesKey, (current = []) => {
        const knownIds = new Set(current.map((item) => item.message_id))
        return [...current, ...turn.filter((item) => !knownIds.has(item.message_id))]
      })
      void client.invalidateQueries({ queryKey: messagesKey })
      void client.invalidateQueries({ queryKey: ['trip-workspace', tripId, userId] })
      void client.invalidateQueries({ queryKey: ['saved-trip', tripId, userId] })
    } catch (cause) {
      if (!favorite && !preference) setDraft((current) => typeof current === 'string' && current ? current : text)
      if (preference && revision !== undefined && id && (!(cause instanceof Error && 'status' in cause) || typeof cause.status !== 'number' || cause.status >= 500)) {
        setPreferenceRetry({ interaction: preference, revision, chatId: id })
      }
      setError(cause instanceof Error ? cause.message : 'Could not send your message. Try again.')
    } finally {
      sendingRef.current = false
      setPendingMessage(null)
      setSending(false)
      void client.invalidateQueries({ queryKey: key })
    }
  }
  const pending = pendingMessage && pendingMessage.conversation_id === chatId ? pendingMessage : null
  const retryPreference = preferenceRetry?.chatId === chatId && preferenceRetry ? () => answerPreference(preferenceRetry.interaction, preferenceRetry.revision) : undefined
  return { chats, setMainChat, selected, chatId, messages: history.data, pending, draft, setDraft, openChat, submit, answerFavorite, answerPreference, retryPreference, canSubmit, change, sending,
    loading, revision: conversation.data?.turn_context?.expected_revision,
    error: error || (list.isError || history.isError || conversation.isError ? 'Could not load chats.' : change.isError ? 'Could not update chat.' : '') }
}
