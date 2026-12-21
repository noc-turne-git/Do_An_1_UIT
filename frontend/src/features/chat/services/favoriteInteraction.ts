import type { QueryClient } from '@tanstack/react-query'
import { useAuthStore } from '../../auth/store/useAuthStore'
import type { ChatMessage, ChatTurn, FavoriteCard } from './chatApi'

export const favoriteLabels = { add: 'Lưu', update: 'Cập nhật', delete: 'Xóa' }

export function favoriteCardsByMessage(messages: ChatMessage[]) {
  const firstMessages = new Map<string, string>()
  const cards = new Map<string, FavoriteCard>()
  for (const { message_id, favorite_card: card } of messages) {
    if (!card) continue
    const first = firstMessages.get(card.confirmation_id) ?? message_id
    firstMessages.set(card.confirmation_id, first)
    if (!cards.has(first) || card.status !== 'pending') cards.set(first, card)
  }
  return cards
}

export function refreshChatSavedPlaces(client: QueryClient, userId: string, turn: ChatTurn) {
  if (turn.saved_places_changed && useAuthStore.getState().user?.id === userId) {
    void client.invalidateQueries({ queryKey: ['places', 'saved', userId] })
  }
}
