import { expect, test } from 'vitest'
import type { ChatMessage, ChatTripRequest } from '../src/features/chat/services/chatApi'
import { tripOverviewUpdates } from '../src/features/chat/services/tripFacts'

function request(city: string | null, source: string | null = null, interests: string[] | null = null) {
  return {
    destination: { city, destination_source: source },
    trip: { start_date: null, end_date: null, duration_days: 3 },
    travelers: { adults: 2, children: null },
    budget: { amount: 6_000_000, currency: 'VND', scope: 'whole_trip' },
    preferences: { interests, pace: null, transport_modes: null },
    meta: { field_sources: { 'trip.duration_days': 'user', 'travelers.adults': 'user', 'budget.amount': 'user',
      'budget.scope': 'user', 'preferences.interests': 'user' }, field_decisions: {} },
  } as unknown as ChatTripRequest
}

function reply(id: string, before: ChatTripRequest | null, after: ChatTripRequest, planning = false): ChatMessage {
  return { message_id: id, conversation_id: 'c', role: 'assistant', content: '', created_at: '',
    planning_turn: planning, previous_trip_snapshot: before, trip_snapshot: after }
}

const undecided = request(null)
const shown = (...messages: ChatMessage[]) => [...tripOverviewUpdates(messages).keys()]

test('shows the trip card when the user picks a destination without asking for a schedule', () => {
  expect(shown(reply('pick', undecided, request('Đà Nẵng', 'user')))).toEqual(['pick'])
})

test('shows the trip card when the assistant picks the destination on request', () => {
  expect(shown(reply('delegate', undecided, request('Đà Nẵng', 'AGENT_DELEGATED')))).toEqual(['delegate'])
})

test('hides the trip card while destinations are only suggested', () => {
  expect(shown(reply('offer', request(null), request(null, null, ['biển'])),
    reply('proposed', undecided, request('Đà Nẵng', 'AGENT_PROPOSED')))).toEqual([])
})

test('hides the trip card on later questions and keeps one card per settled destination', () => {
  const settled = request('Đà Nẵng', 'user')
  expect(shown(
    reply('pick', undecided, settled),
    reply('question', settled, settled),
    reply('interest', settled, request('Đà Nẵng', 'user', ['biển'])),
    reply('change', settled, request('Nha Trang', 'user')),
  )).toEqual(['pick', 'change'])
})

test('compares with the earlier message when a saved reply has no previous snapshot', () => {
  const settled = request('Đà Nẵng', 'user')
  expect(shown(reply('pick', null, settled), reply('question', null, settled))).toEqual(['pick'])
})
