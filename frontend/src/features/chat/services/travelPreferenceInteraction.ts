import type { ChatMessage, ManagementCard, SuggestionCard, NextTripOffer } from './chatApi'

type Card = ManagementCard | SuggestionCard | NextTripOffer
function cardsByMessage<T extends Card>(messages: ChatMessage[], getCard: (message: ChatMessage) => T | null | undefined) {
  const first = new Map<string, string>()
  const cards = new Map<string, T>()
  for (const message of messages) {
    const card = getCard(message)
    if (!card) continue
    const id = 'card_id' in card ? card.card_id : card.offer_id
    const messageId = first.get(id) ?? message.message_id
    first.set(id, messageId)
    if (!cards.has(messageId) || card.status !== 'pending') cards.set(messageId, card)
  }
  return cards
}
export function travelPreferenceCards(messages: ChatMessage[]) {
  return {
    management: cardsByMessage(messages, message => message.travel_preferences_card),
    suggestions: cardsByMessage(messages, message => message.trip_preference_suggestion_card),
    nextTrip: cardsByMessage(messages, message => message.next_trip_offer),
  }
}
