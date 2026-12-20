import type { ChatMessage, ChatTripRequest } from './chatApi'

export function tripFacts(request: ChatTripRequest) {
  const { destination, trip, travelers, budget, preferences, meta } = request
  const known = (path: string) => meta.field_decisions[path] !== 'DECLINED'
    && (meta.field_sources[path] === 'user'
      || (path.startsWith('trip.') && meta.field_sources[path] === 'inferred'))
  const adults = known('travelers.adults') ? travelers.adults : null
  const children = known('travelers.children') ? travelers.children : null
  return {
    destination: destination.destination_source === 'user' || destination.destination_source === 'AGENT_DELEGATED'
      ? destination.city : null,
    start: known('trip.start_date') ? trip.start_date : null,
    end: known('trip.end_date') ? trip.end_date : null,
    duration: known('trip.duration_days') ? trip.duration_days : null,
    adults,
    children,
    count: adults !== null && children !== null ? adults + children : null,
    budget: known('budget.amount') && budget.amount !== null ? budget : null,
    budgetScope: known('budget.scope') ? budget.scope : null,
    interests: known('preferences.interests') ? preferences?.interests ?? [] : [],
    pace: known('preferences.pace') ? preferences?.pace : null,
    transport: known('preferences.transport_modes') ? preferences?.transport_modes ?? [] : [],
  }
}

export function tripOverviewKey(request?: ChatTripRequest | null) {
  if (!request) return null
  const { budget, budgetScope, ...facts } = tripFacts(request)
  return JSON.stringify({
    ...facts,
    budget: budget && [budget.amount, budget.currency, budgetScope],
    interests: [...facts.interests].sort(),
    transport: [...facts.transport].sort(),
    confirmedDates: ['trip.start_date', 'trip.end_date', 'trip.duration_days']
      .filter((field) => request.meta.field_sources[field] === 'user'),
  })
}

export function tripOverviewUpdates(messages: ChatMessage[]) {
  const updates = new Map<string, ChatTripRequest>()
  let previous: string | null = null
  for (const message of messages) {
    if (!message.trip_snapshot) continue
    if (message.previous_trip_snapshot) previous = tripOverviewKey(message.previous_trip_snapshot)
    const current = tripOverviewKey(message.trip_snapshot)
    if (current !== previous) updates.set(message.message_id, message.trip_snapshot)
    previous = current
  }
  return updates
}

export function tripOverviewLabels(request: ChatTripRequest) {
  const { destination, start, end, duration, count, adults, children, budget, interests, pace, transport } = tripFacts(request)
  const labels = new Set<string>()
  if (destination) labels.add('Điểm đến:')
  if (start || end || duration !== null) {
    labels.add('Thời gian:')
    labels.add('Thời lượng:')
  }
  if (count !== null || adults !== null || children !== null) {
    labels.add('Số người:')
    labels.add('Số khách:')
  }
  if (budget) labels.add('Ngân sách:')
  if (interests.length) labels.add('Sở thích:')
  if (pace) labels.add('Nhịp độ:')
  if (transport.length) labels.add('Di chuyển:')
  return labels
}
