import type { PreferenceInventory, PreferenceCommand, PreferenceValue } from '../../preferences/travelPreferences'
import { supabase } from '../../../lib/supabase'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'

const ANONYMOUS_SESSION_STORAGE_KEY = 'travelio.anonymous_session_id'
const CHAT_TURN_TIMEOUT_MS = 480_000
const CHAT_PROGRESS_INTERVAL_MS = 1_000
const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? ''
let anonymousSessionPromise: Promise<string> | null = null

type Itinerary = SavedItinerary['itinerary']
export type ChatItineraryBudget = Pick<Itinerary, 'currency' | 'budget_cost_categories'> & {
  accommodation_total?: NonNullable<Itinerary['days'][number]['day_total_cost']> | null
  accommodation_nights?: number | null
  days: (Pick<Itinerary['days'][number], 'day' | 'day_total_cost' | 'price_status'> & {
    flexible_cost?: Itinerary['days'][number]['day_total_cost']
  })[]
}

export type FavoriteAnswer = { confirmation_id: string; decision: 'confirm' | 'cancel' }
export type FavoriteCard = {
  confirmation_id: string
  action: 'add' | 'update' | 'delete'
  place_name: string
  current_note: string | null
  proposed_note: string | null
  expires_at: string
  revision: number
  status: 'pending' | 'confirmed' | 'cancelled' | 'expired' | 'conflict'
}

export type ManagementAnswer = { proposal_id: string; decision: 'confirm' | 'cancel' }
export type LegacyResolution = { group: string; selected: Record<string, PreferenceValue[]> }
type LegacyNoteChange = { group: string; index: number; value: string | null }
export type ManagementAction = { legacy_resolution?: LegacyResolution; legacy_note?: LegacyNoteChange; card_id: string; command?: PreferenceCommand; refresh?: boolean; cursor?: string }
export type ManagementCard = { card_id: string; revision: number; expires_at: string; inventory: PreferenceInventory;
  group: string | null; legacy_resolution?: LegacyResolution | null; legacy_note?: LegacyNoteChange | null; next_cursor: string | null; command: PreferenceCommand | null; before: PreferenceValue | null;
  after: PreferenceValue | null; status: 'listed' | 'pending' | 'confirmed' | 'cancelled' | 'expired' | 'conflict' | 'unchanged' }
export type SuggestionCard = { offer_id: string; revision: number; expires_at: string; trip_id: string; workflow_id: string; episode_id: string;
  items: { option_id: string; label: string; group: string; target_scope: 'food' | 'activity' | 'lodging'; status?: 'pending' | 'accepted' | 'declined' | 'stale' }[];
  status: 'pending' | 'applied' | 'partially_applied' | 'skipped' | 'stale' | 'expired' }
export type SuggestionAnswer = { offer_id: string; decision: 'apply' | 'skip'; option_ids: string[] }
export type NextTripOffer = { offer_id: string; revision: number; expires_at: string; destinations: string[]; description: string;
  start_date: string | null; end_date: string | null; duration_days: number | null; months: string[];
  adults: number | null; children: number | null; infants: number | null; pets: number | null;
  status: 'pending' | 'continued' | 'declined' | 'stale' | 'expired' }
export type NextTripAnswer = { offer_id: string; decision: 'continue' | 'decline' }
export type ChatMessage = {
  search_results?: SearchPresentation | null
  destination_showcase?: DestinationShowcase | null
  trip_preference_suggestion_card?: SuggestionCard | null
  next_trip_offer?: NextTripOffer | null
  travel_preferences_card?: ManagementCard | null
  favorite_card?: FavoriteCard | null
  message_id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
  trip_snapshot?: ChatTripRequest | null
  previous_trip_snapshot?: ChatTripRequest | null
  planning_turn?: boolean | null
  itinerary_id?: string | null
  itinerary_display?: string | null
  itinerary_budget?: ChatItineraryBudget | null
  route_result?: RouteResult | null
}

export type SearchPresentation = {
  text: string
  introduction: string
  conclusion: string
  items: Array<{
    price_label: string
    category_label: string | null
    distance_km: number | null
    place: {
      place_id: string; name: string; address: string | null; description: string | null
      rating: number | null; rating_count: number | null; business_status: string | null
      photos: Array<{ url?: string | null; attributions?: string[] | null }> | null
    }
  }>
}

export type DestinationShowcase = {
  question_id: string
  episode_id: string
  generated_at: string
  window_start: string
  window_end: string
  window_kind: 'trip' | 'requested' | 'reference'
  cities: Record<string, string>
  content: {
    introduction: string
    destinations: Array<{ area_id: string; headline: string; description: string; why_it_fits: string
      highlights: Array<{ place_id: string; experience: string }>
      events: Array<{ source_id: string; name: string; start_date: string; end_date: string; location: string
        experience: string; evidence: string; image_index: number | null }>
      considerations: string }>
    comparison: Array<{ criterion: string; values: Array<{ area_id: string; text: string }> }>
    recommendation: string
    follow_up_question: string
  }
  places: Array<{ place_id: string; name: string; area_id: string; address: string | null
    description: string | null; category: string | null; rating: number | null
    price: Record<string, unknown> | null; photos: Array<{ url: string; attributions?: string[] }> }>
  sources: Array<{ source_id: string; area_id: string; title: string; url: string; excerpt: string
    retrieved_at: string; images: Array<{ url: string; description: string }> }>
  warnings: string[]
}

export type RouteResult = {
  status: 'COMPLETED' | 'NEEDS_INPUT' | 'NEEDS_CHOICE' | 'FAILED'
  stops: Array<{ place_id: string; name: string; latitude: number | null; longitude: number | null }>
  options: Array<{ mode: 'car' | 'motorbike' | 'bicycle' | 'walking'; distance_m: number; duration_minutes: number;
    estimated: boolean; legs: Array<{ from_place_id: string; to_place_id: string; distance_m: number;
      duration_minutes: number; method: 'OSRM' | 'HAVERSINE'; geometry: [number, number][] | null }> }>
  message?: string | null
  error_code?: string | null
  choices: Array<Record<string, unknown>>
}

export type PlanningAction =
  | { kind: 'decline' | 'unknown' }
  | { kind: 'confirm_identity'; reference: string; place_id: string }
  | { kind: 'approve_scope'; area_ids: string[] }
  | { kind: 'confirm_price_facts'; place_id: string; tariff_fingerprint: string; selection: Record<string, unknown> }
  | { kind: 'confirm_accommodation_nights'; nights: number }
  | { kind: 'confirm_request_patch'; changes: Array<{ field: string; previous: unknown; value: unknown }> }

export type PlanningAnswer = {
  question_id: string
  expected_input_revision: number
  option_id?: string
  action: PlanningAction
}

export type ChatDestinationOption = {
  option_id: string
  city: string
  province?: string | null
  country?: string | null
  reason?: string | null
  rank?: number | null
}

export type ChatQuestion = {
  kind?: string
  question_id: string | null
  episode_id: string | null
  status: string
  question: string
  fields: string[]
  options: ChatDestinationOption[]
  items?: Array<{ no: number; fields: string[]; text: string }>
  interaction?: {
    question_id: string
    input_revision: number
    issue: string
    fields: string[]
    evidence: Record<string, unknown>
    current_values: Record<string, unknown>
    options: Array<{ option_id: string; label: string; action: PlanningAction }>
  } | null
}

export type ChatTripRequest = {
  destination: { city: string | null; destination_source: string | null; avoid_places?: string[] }
  trip: { start_date: string | null; end_date: string | null; duration_days: number | null }
  travelers: { adults: number | null; children: number | null }
  budget: { amount: number | null; currency: string; scope: string | null }
  preferences?: { interests: string[] | null; pace: string | null; transport_modes: string[] | null }
  additional_constraints?: { type: string; description: string }[]
  meta: { field_sources: Record<string, string>; field_decisions: Record<string, string> }
}

export type CompletedItinerary = {
  itinerary: SavedItinerary['itinerary']
  itinerary_preview?: Omit<SavedItinerary, 'itinerary'> | null
  itinerary_id: string
}

export type ChatCheckpoint = {
  revision: number
  trip_request?: ChatTripRequest | null
  workflow_id: string | null
  episode_id: string | null
  transitions: number | null
  questions: ChatQuestion[]
  input_revision?: number | null
  phase?: string | null
  readiness?: string | null
  planning_outcome?: 'completed' | 'blocked' | 'infeasible' | 'timeout' | 'validation_failed' | 'error' | null
  itinerary?: SavedItinerary['itinerary'] | null
  itinerary_preview?: Omit<SavedItinerary, 'itinerary'> | null
  itinerary_id?: string | null
  itinerary_display?: string | null
  saved_itinerary_id?: string | null
  trip_id?: string | null
  latest_itinerary?: CompletedItinerary | null
}

export type ConversationListItem = {
  conversation_id: string
  title: string
  trip_id: string | null
  trip_title: string | null
  saved_itinerary_id: string | null
  start_date: string | null
  end_date: string | null
}

export type ChatTurn = ChatMessage & ChatCheckpoint & {
  assistant: ChatMessage
  travel_preferences_changed?: boolean
  saved_places_changed?: boolean
  trip_summary: ChatMessage | null
  parser_status: 'clarifying' | 'ready' | 'error'
  missing_fields: string[]
  error_code: string | null
  input_id: string
  workflow_status: 'parsing' | 'clarifying' | 'planning' | 'validating' | 'awaiting_relaxation' | 'completed' | 'failed' | null
  clarification_round: number
  destination_round: number
  remaining_destination_rounds: number
  selection_policy: Record<string, unknown> | null
}

export type ChatTurnContext = {
  input_id: string
  destination_option_id?: string
  workflow_id?: string
  episode_id?: string
  question_id?: string
  expected_revision?: number
  expected_transitions?: number
  expected_input_revision?: number
  planning_answer?: PlanningAnswer
  trip_preference_suggestion_answer?: SuggestionAnswer
  next_trip_answer?: NextTripAnswer
  travel_preference_action?: ManagementAction
  travel_preference_answer?: ManagementAnswer
  favorite_answer?: FavoriteAnswer
}

const planningStages = ['finding_places', 'estimating_budget', 'building_itinerary', 'checking_itinerary'] as const
export type ChatPlanningStage = typeof planningStages[number]
export type ChatPlanningProgress = { stage: ChatPlanningStage; trip_request?: ChatTripRequest }

function storedAnonymousSessionId(): string | null {
  return localStorage.getItem(ANONYMOUS_SESSION_STORAGE_KEY)
}

async function getAnonymousSessionId(): Promise<string> {
  const existing = storedAnonymousSessionId()
  if (existing) return existing
  if (!anonymousSessionPromise) {
    anonymousSessionPromise = fetch(`${apiBaseUrl}/api/v1/chat/anonymous-sessions`, {
      method: 'POST',
      signal: AbortSignal.timeout(10000),
    }).then(async (response) => {
      if (!response.ok) throw new Error('Không thể tạo phiên chat ẩn danh. Vui lòng thử lại.')
      const payload = await response.json() as { anonymous_session_id: string }
      localStorage.setItem(ANONYMOUS_SESSION_STORAGE_KEY, payload.anonymous_session_id)
      return payload.anonymous_session_id
    }).finally(() => { anonymousSessionPromise = null })
  }
  return anonymousSessionPromise
}

function watchPlanningProgress(progressId: string, authHeaders: Record<string, string>,
  onProgress: (progress: ChatPlanningProgress) => void) {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout>

  async function poll() {
    try {
      const response = await fetch(`${apiBaseUrl}/api/v1/chat/progress`, {
        headers: { ...authHeaders, 'X-Chat-Progress-ID': progressId },
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4_000)]),
      })
      if (response.ok) {
        const { stage, trip_request } = await response.json() as Partial<ChatPlanningProgress>
        if (!controller.signal.aborted && stage && planningStages.includes(stage)) onProgress({ stage, trip_request })
      }
    } catch {
      // A failed progress read does not interrupt the chat request.
    } finally {
      if (!controller.signal.aborted) timer = setTimeout(poll, CHAT_PROGRESS_INTERVAL_MS)
    }
  }

  timer = setTimeout(poll, CHAT_PROGRESS_INTERVAL_MS)
  return () => {
    clearTimeout(timer)
    controller.abort()
  }
}

async function request<T>(path: string, body?: unknown, onProgress?: (progress: ChatPlanningProgress) => void,
  method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const { data, error } = supabase
    ? await supabase.auth.getSession()
    : { data: { session: null }, error: null }
  if (error) throw new Error('Không thể kiểm tra phiên đăng nhập. Vui lòng thử lại.')
  const accessToken = data.session?.access_token
  const anonymousSessionId = accessToken ? null : await getAnonymousSessionId()
  const authHeaders: Record<string, string> = accessToken
    ? { Authorization: `Bearer ${accessToken}` }
    : { 'X-Anonymous-Session-ID': anonymousSessionId! }
  const progressId = onProgress ? crypto.randomUUID() : undefined
  const stopWatching = progressId && onProgress ? watchPlanningProgress(progressId, authHeaders, onProgress) : undefined
  try {
    const response = await fetch(`${apiBaseUrl}/api/v1/chat${path}`, {
      method,
      headers: {
        ...authHeaders,
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...(progressId ? { 'X-Chat-Progress-ID': progressId } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: path === '/messages' && import.meta.env.VITE_DISABLE_EXECUTION_TIMEOUTS === 'true'
        ? undefined : AbortSignal.timeout(path === '/messages' ? CHAT_TURN_TIMEOUT_MS : 90_000),
    })
    if (!response.ok) {
      console.error('chat.request_failed', { status: response.status, requestId: response.headers.get('X-Request-ID') })
      const payload = await response.json().catch(() => null)
      throw Object.assign(new Error(payload?.error?.message ?? 'Không thể kết nối chat. Vui lòng thử lại.'), {
        status: response.status,
      })
    }
    if (response.status === 204) return undefined as T
    return await response.json() as T
  } finally {
    stopWatching?.()
  }
}

export type ConversationSummary = { conversation_id: string; trip_id: string | null; title: string | null; updated_at: string }
type ChatDetails = { destination?: string; when?: string; budget?: string; travelers?: number }
type Conversation = {
  conversation_id: string; trip_id: string | null; trip_details: ChatDetails
  turn_context?: Omit<ChatTurnContext, 'input_id'> | null
}

export const chatApi = {
  conversation: (id: string) => request<Conversation>('/conversations/' + encodeURIComponent(id)),
  saveDetails: (changes: ChatDetails, id?: string) => id
    ? request<Conversation>('/conversations/' + encodeURIComponent(id) + '/trip-details', changes)
    : request<Conversation>('/conversations', { trip_details: changes }),
  list: () => request<ConversationListItem[]>('/conversations'),
  create: (tripId?: string, title?: string) => request<{ conversation_id: string }>('/conversations', { trip_id: tripId, title }),
  rename: (conversationId: string, title: string) =>
    request<{ conversation_id: string; title: string }>(
      `/conversations/${encodeURIComponent(conversationId)}`, { title }, undefined, 'PATCH'),
  delete: (conversationId: string) =>
    request<void>(
      `/conversations/${encodeURIComponent(conversationId)}`, undefined, undefined, 'DELETE'),
  saveTrip: (conversationId: string, itineraryId: string, revision: number) =>
    request<ChatCheckpoint>(`/conversations/${encodeURIComponent(conversationId)}/save-trip`, {
      itinerary_id: itineraryId,
      expected_revision: revision,
    }),
  send: (content: string, conversationId?: string, context?: ChatTurnContext,
    onProgress?: (progress: ChatPlanningProgress) => void) => request<ChatTurn>('/messages', {
    content,
    conversation_id: conversationId,
    input_id: context?.input_id ?? crypto.randomUUID(),
    workflow_id: context?.workflow_id,
    episode_id: context?.episode_id,
    question_id: context?.question_id,
    destination_option_id: context?.destination_option_id,
    expected_revision: context?.expected_revision,
    expected_transitions: context?.expected_transitions,
    expected_input_revision: context?.expected_input_revision,
    planning_answer: context?.planning_answer,
    favorite_answer: context?.favorite_answer,
    travel_preference_action: context?.travel_preference_action,
    trip_preference_suggestion_answer: context?.trip_preference_suggestion_answer,
    next_trip_answer: context?.next_trip_answer,
    travel_preference_answer: context?.travel_preference_answer,
  }, onProgress),
  history: (conversationId: string) => request<ChatMessage[]>(`/conversations/${encodeURIComponent(conversationId)}/messages`),
  checkpoint: (conversationId: string) => request<ChatCheckpoint>(
    `/conversations/${encodeURIComponent(conversationId)}/checkpoint`),
}
