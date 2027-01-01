import type { ChatMessage, ChatTripRequest, ChatCheckpoint, CompletedItinerary } from './chatApi'

export function tripFacts(request: ChatTripRequest) {
  const { destination, trip, travelers, budget, preferences, additional_constraints, meta } = request
  const known = (path: string) => meta.field_decisions[path] !== 'DECLINED'
    && (meta.field_sources[path] === 'user'
      || (path.startsWith('trip.') && meta.field_sources[path] === 'inferred'))
  const adults = known('travelers.adults') ? travelers.adults : null
  const children = known('travelers.children') ? travelers.children : null
  const avoidedPlaces = known('destination.avoid_places') ? destination.avoid_places ?? [] : []
  const avoidanceRules = known('additional_constraints') ? (additional_constraints ?? [])
    .filter(({ type }) => type === 'avoid_region' || type === 'avoid_place_type')
    .map(({ description }) => description) : []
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
    avoidances: [...new Set([...avoidedPlaces, ...avoidanceRules].filter((value) => value.trim()))],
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
    avoidances: [...facts.avoidances].sort(),
    transport: [...facts.transport].sort(),
  })
}

export function tripOverviewUpdates(messages: ChatMessage[]) {
  const updates = new Map<string, ChatTripRequest>()
  let previous: string | null = null
  let previousDestination: string | null = null
  for (const message of messages) {
    if (!message.trip_snapshot) continue
    const baseline: string | null = message.previous_trip_snapshot
      ? tripOverviewKey(message.previous_trip_snapshot) : previous
    const current = tripOverviewKey(message.trip_snapshot)
    const planningTurn = message.planning_turn ?? Boolean(message.itinerary_id)
    const destination = tripFacts(message.trip_snapshot).destination
    const destinationBefore: string | null = message.previous_trip_snapshot
      ? tripFacts(message.previous_trip_snapshot).destination : previousDestination
    const destinationSettled = destination !== null && destination !== destinationBefore
    if ((planningTurn && current !== baseline) || destinationSettled) updates.set(message.message_id, message.trip_snapshot)
    previous = current
    previousDestination = destination
  }
  return updates
}

export function tripOverviewLabels(request: ChatTripRequest) {
  const { destination, start, end, duration, count, adults, children, budget, interests, avoidances, pace, transport } = tripFacts(request)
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
  if (avoidances.length) labels.add('Cần tránh:')
  if (pace) labels.add('Nhịp độ:')
  if (transport.length) labels.add('Di chuyển:')
  return labels
}

/** The checkpoint's own completed itinerary, or the last one completed earlier in the conversation. */
export function completedItinerary(checkpoint?: ChatCheckpoint): CompletedItinerary | null {
  if (checkpoint?.planning_outcome === 'completed' && checkpoint.itinerary && checkpoint.itinerary_id) {
    return { itinerary: checkpoint.itinerary, itinerary_preview: checkpoint.itinerary_preview, itinerary_id: checkpoint.itinerary_id }
  }
  return checkpoint?.latest_itinerary ?? null
}
