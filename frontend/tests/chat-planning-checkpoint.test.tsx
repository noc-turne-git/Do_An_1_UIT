import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatsHome } from '../src/features/chat/components/ChatsHome'
import { ChatBudgetChart } from '../src/features/chat/components/ChatRichCards'
import { ConversationActions } from '../src/features/chat/components/ConversationActions'
import { ChatsOverlay } from '../src/features/chat/components/ChatsOverlay'
import { chatApi, type ChatCheckpoint, type ChatTurn, type ManagementCard } from '../src/features/chat/services/chatApi'
import { getSavedTrip, type SavedItinerary } from '../src/features/itinerary/services/itineraryService'

const auth = vi.hoisted(() => ({
  ready: false,
  user: { id: 'test-user', firstName: 'An', lastName: '' },
}))
vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: Object.assign((select: (state: typeof auth) => unknown) => select(auth), { getState: () => auth }),
}))
vi.mock('../src/features/itinerary/services/itineraryService', () => ({ getSavedTrip: vi.fn() }))
vi.mock('../src/features/chat/services/chatApi', () => ({
  chatApi: { checkpoint: vi.fn(), history: vi.fn(), send: vi.fn(), saveTrip: vi.fn(), rename: vi.fn(), delete: vi.fn(), list: vi.fn(), create: vi.fn() },
}))
vi.mock('../src/features/place/hooks/usePlaces', () => ({
  useSavedPlaceCollection: () => ({
    places: [{ id: 'saved-place', name: 'Yersin Park', location: 'Da Lat', areaId: 'da_lat', category: 'Park' }],
    toggleSaved: vi.fn(), isLoading: false, isError: false,
  }),
  useDiscoverPlaces: () => ({ data: undefined, isPending: false }),
}))
vi.mock('../src/features/trip', () => ({ useTrips: () => ({ data: [] }) }))
vi.mock('../src/features/trip/components/NewTripModal', () => ({ NewTripModal: () => null }))
vi.mock('../src/features/trip/components/TripFieldModals', () => ({ TripFieldModals: () => null }))

afterEach(() => {
  cleanup()
  auth.ready = false
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it('opens a preference deletion proposal without adding a synthetic user message', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const path = 'travelStyle.companions'
  const item = { path, id: 'solo', value: 'Solo', revision: 'item-revision' }
  const card: ManagementCard = { card_id: 'list', revision: 1, status: 'listed', group: null,
    expires_at: new Date(Date.now() + 60000).toISOString(), next_cursor: null, before: null, after: null, command: null,
    inventory: { items: [item], review_paths: [], legacy_values: {}, revision: 'inventory-revision',
      path_revisions: { [path]: 'path-revision' },
      paths: { [path]: { overlay: 'Travel party', choices: ['Solo'], multiple: true, other: null, text_limit: 0 } } } }
  const checkpoint: ChatCheckpoint = { revision: 1, questions: [], trip_request: null, workflow_id: null, episode_id: null, transitions: null }
  const saved = { conversation_id: 'conversation', created_at: '' }
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(checkpoint)
  vi.mocked(chatApi.history).mockResolvedValueOnce([
    { ...saved, message_id: 'list-input', role: 'user', content: 'Show my saved preferences' },
    { ...saved, message_id: 'list-reply', role: 'assistant', content: 'Here are your preferences.', travel_preferences_card: card },
  ]).mockImplementation(() => new Promise(() => {}))
  let completeTurn!: (turn: ChatTurn) => void
  vi.mocked(chatApi.send).mockImplementation(() => new Promise(resolve => { completeTurn = resolve }))
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)

  const command = { action: 'delete', path, item_id: item.id, expected_revision: item.revision } as const
  fireEvent.click(await screen.findByRole('button', { name: 'Delete Solo' }))
  expect(chatApi.send).toHaveBeenCalledWith('Travel preferences', 'conversation', expect.objectContaining({
    travel_preference_action: { card_id: 'list', command }, expected_revision: 1,
  }), expect.any(Function))
  expect(screen.getAllByRole('article', { name: 'Tin nhắn của bạn' })).toHaveLength(1)

  await act(async () => completeTurn({
    ...checkpoint, ...saved, revision: 2, message_id: 'card-input', role: 'user', content: 'Travel preferences',
    assistant: { ...saved, message_id: 'delete-reply', role: 'assistant', content: 'Review the change.',
      travel_preferences_card: { ...card, card_id: 'proposal', command, status: 'pending', revision: 2, before: 'Solo' } },
    trip_summary: null, parser_status: 'clarifying', missing_fields: [], input_id: 'input', error_code: null, workflow_status: null,
    clarification_round: 0, destination_round: 0, remaining_destination_rounds: 0, selection_policy: null,
  }))
  expect(await screen.findByRole('heading', { name: 'Delete preference' })).toBeTruthy()
  expect(screen.getAllByRole('article', { name: 'Tin nhắn của bạn' })).toHaveLength(1)
})

it('keeps trip cards at their original turns and restores them from message history', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.history).mockResolvedValue([])
  const initial: ChatCheckpoint = {
    revision: 1, workflow_id: 'workflow', episode_id: 'episode', transitions: 1, questions: [],
    trip_request: {
      destination: { city: 'Nha Trang', destination_source: 'user' },
      trip: { start_date: null, end_date: null, duration_days: null },
      travelers: { adults: null, children: 0 },
      budget: { amount: null, currency: 'VND', scope: null },
      meta: { field_sources: { 'travelers.children': 'default' }, field_decisions: {} },
    },
  }
  vi.mocked(chatApi.checkpoint).mockResolvedValue(initial)
  const next: ChatTurn = {
    ...initial, revision: 2, message_id: 'message', conversation_id: 'conversation', role: 'user',
    content: '3 days, 2 adults, no children, 5000000 VND', created_at: '',
    assistant: { message_id: 'reply', conversation_id: 'conversation', role: 'assistant', created_at: '',
      planning_turn: true,
      content: [
        'Mình sẽ lên kế hoạch cho chuyến đi **Nha Trang** mà bạn đã chọn nhé!',
        '📍 **Điểm đến:** Nha Trang',
        '📅 **Thời gian:** 3 ngày',
        '👥 **Số người:** 2 người lớn, 0 trẻ em',
        '1. Bạn dự định khởi hành ngày nào?',
      ].join('\n\n') },
    trip_summary: null, parser_status: 'clarifying', error_code: null, missing_fields: [], input_id: 'input',
    workflow_status: 'clarifying', clarification_round: 1, destination_round: 0, remaining_destination_rounds: 3,
    selection_policy: null,
    trip_request: {
      ...initial.trip_request!,
      trip: { start_date: null, end_date: null, duration_days: 3 },
      travelers: { adults: 2, children: 0 },
      budget: { amount: 5000000, currency: 'VND', scope: 'whole_trip' },
      preferences: { interests: null, pace: null, transport_modes: ['ô tô'] },
      additional_constraints: [
        { type: 'avoid_place_type', description: 'Luôn tránh các hoạt động trên thuyền vì dễ say sóng' },
        { type: 'place_feature', description: 'Ưu tiên hoạt động ngoài trời' },
      ],
      meta: { field_sources: { 'trip.duration_days': 'user', 'travelers.adults': 'user', 'travelers.children': 'user',
        'budget.amount': 'user', 'preferences.transport_modes': 'user', 'additional_constraints': 'user' }, field_decisions: {} },
    },
  }
  vi.mocked(chatApi.send).mockResolvedValue(next)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const { unmount } = render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(await screen.findByRole('button', { name: 'Nha Trang' })).toBeTruthy()
  for (const label of ['When', 'Who', 'Budget']) expect(screen.getByRole('button', { name: label })).toBeTruthy()
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: next.content } })
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  expect(await screen.findByRole('button', { name: '3 days' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '2 people' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '5.000.000 VND' })).toBeTruthy()
  const overview = screen.getByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(overview.textContent).toContain('Nha Trang')
  expect(overview.textContent).toContain('3 ngày')
  expect(overview.textContent).toContain('5.000.000 ₫')
  expect(overview.textContent).toContain('2 khách')
  expect(overview.textContent).toContain('ô tô')
  expect(within(overview).getByText('Cần tránh')).toBeTruthy()
  expect(within(overview).getByText('Luôn tránh các hoạt động trên thuyền vì dễ say sóng')).toBeTruthy()
  expect(within(overview).queryByText('Ưu tiên hoạt động ngoài trời')).toBeNull()
  const transportValue = within(overview).getByText('ô tô')
  expect(transportValue.parentElement?.querySelector('svg.lucide-car-front')).toBeTruthy()
  const reply = screen.getByRole('article', { name: 'Phản hồi từ Travelio' })
  const update = screen.getByRole('article', { name: 'Cập nhật thông tin chuyến đi' })
  expect(within(update).getByRole('region', { name: 'Chuyến đi hiện tại' })).toBe(overview)
  expect(update.nextElementSibling).toBe(reply)
  expect(within(reply).queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  expect(overview.compareDocumentPosition(within(reply).getByRole('listitem')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  const followUp: ChatTurn = {
    ...next, message_id: 'follow-up', content: 'Mình thích ngắm bình minh. Điểm tham quan thứ hai ngày 2 có vé vào cửa không?',
    trip_request: {
      ...next.trip_request!,
      preferences: { ...next.trip_request!.preferences!, interests: ['ngắm bình minh'] },
      meta: { ...next.trip_request!.meta, field_sources: {
        ...next.trip_request!.meta.field_sources, 'preferences.interests': 'user',
      } },
    },
    assistant: { ...next.assistant, message_id: 'follow-up-reply', planning_turn: false,
      previous_trip_snapshot: next.trip_request,
      content: '## Thông tin địa điểm — Thác Prenn\n\n📍 **Điểm đến:** Nha Trang\n\n📅 **Thời lượng:** 3 ngày' },
  }
  let completeTurn!: (turn: ChatTurn) => void
  vi.mocked(chatApi.send).mockImplementationOnce((_content, _id, _context, onProgress) => {
    onProgress?.({ stage: 'finding_places', trip_request: next.trip_request! })
    return new Promise<ChatTurn>((resolve) => { completeTurn = resolve })
  })
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: followUp.content } })
  expect(within(update).getByRole('region', { name: 'Chuyến đi hiện tại' }).textContent).toContain('5.000.000 ₫')
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  expect(await screen.findByText('Đang tìm địa điểm…')).toBeTruthy()
  expect(screen.getAllByRole('region', { name: 'Chuyến đi hiện tại' })).toHaveLength(1)
  expect(within(update).getByRole('region', { name: 'Chuyến đi hiện tại' })).toBe(overview)
  await act(async () => { completeTurn(followUp) })
  const ordinaryReply = screen.getAllByRole('article', { name: 'Phản hồi từ Travelio' })[1]
  const originalCard = screen.getByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(within(ordinaryReply).queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  expect(within(ordinaryReply).getByRole('heading', { name: 'Thác Prenn' })).toBeTruthy()
  expect(originalCard.compareDocumentPosition(ordinaryReply) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()

  const changed: ChatTurn = {
    ...next, revision: 3, message_id: 'changed', content: 'Thêm một trẻ em, đi 21 đến 23/12',
    assistant: { ...next.assistant, message_id: 'changed-reply',
      content: 'Bạn muốn đi bằng phương tiện nào? Mình sẽ dùng thông tin này để tính thời gian di chuyển.' },
    trip_request: {
      ...next.trip_request!, travelers: { adults: 2, children: 1 },
      destination: { ...next.trip_request!.destination, avoid_places: ['Bến tàu'] },
      trip: { start_date: '2026-12-21', end_date: '2026-12-23', duration_days: null },
      budget: { amount: 8000000, currency: 'VND', scope: 'whole_trip' },
      meta: { field_sources: { ...next.trip_request!.meta.field_sources,
        'trip.start_date': 'user', 'trip.end_date': 'user', 'destination.avoid_places': 'user' }, field_decisions: {} },
    },
  }
  vi.mocked(chatApi.send).mockImplementationOnce((_content, _id, _context, onProgress) => {
    onProgress?.({ stage: 'finding_places', trip_request: changed.trip_request! })
    return new Promise<ChatTurn>((resolve) => { completeTurn = resolve })
  })
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: changed.content } })
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  expect(await screen.findByRole('button', { name: '8.000.000 VND' })).toBeTruthy()
  const confirmation = screen.getByText('Mình đã nhận thông tin chuyến đi.')
  const previewCard = within(confirmation.closest('article')!).getByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(previewCard.textContent).toContain('8.000.000 ₫')
  expect(within(previewCard).getByText('Ngân sách')).toBeTruthy()
  expect(previewCard.compareDocumentPosition(screen.getByText('Đang tìm địa điểm…'))
    & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  await act(async () => { completeTurn(changed) })
  expect(screen.queryByText('Đang tìm địa điểm…')).toBeNull()
  expect(await screen.findByRole('button', { name: '3 people' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '3 days' })).toBeTruthy()
  const cards = screen.getAllByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(cards).toHaveLength(2)
  expect(cards[0].textContent).toContain('5.000.000 ₫')
  expect(cards[1].textContent).toContain('3 khách')
  expect(cards[1].textContent).toContain('8.000.000 ₫')
  const updates = screen.getAllByRole('article', { name: 'Cập nhật thông tin chuyến đi' })
  expect(updates[0]).toBe(update)
  expect(screen.getByText(changed.content).closest('article')?.nextElementSibling).toBe(updates[1])
  expect(updates[1].nextElementSibling?.textContent).toContain('Bạn muốn đi bằng phương tiện nào?')
  act(() => client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], { ...initial, revision: 4 }))
  expect(await screen.findByRole('button', { name: 'Who' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Budget' })).toBeTruthy()
  expect(screen.getAllByRole('region', { name: 'Chuyến đi hiện tại' }).map((card) => card.textContent))
    .toEqual(cards.map((card) => card.textContent))
  unmount()
  client.clear()

  // Ordinary turns do not get a card even when their snapshot changes.
  vi.mocked(chatApi.history).mockResolvedValue([
    { ...followUp.assistant, trip_snapshot: followUp.trip_request },
    changed,
    { ...changed.assistant, trip_snapshot: changed.trip_request },
  ])
  const reloaded = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  render(<QueryClientProvider client={reloaded}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  const restoredCard = await screen.findByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(screen.getAllByRole('region', { name: 'Chuyến đi hiện tại' })).toHaveLength(1)
  expect(restoredCard.textContent).toContain('8.000.000 ₫')
  expect(within(restoredCard).getByText('Ngân sách')).toBeTruthy()
  expect(within(restoredCard).getByText('Luôn tránh các hoạt động trên thuyền vì dễ say sóng')).toBeTruthy()
  expect(within(restoredCard).getByText('Bến tàu')).toBeTruthy()
  reloaded.clear()
})

it('skips the trip card when the first chat reply reads an existing trip', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const tripRequest = {
    destination: { city: 'Đà Lạt', destination_source: 'user' },
    trip: { start_date: '2027-01-03', end_date: '2027-01-05', duration_days: 3 },
    travelers: { adults: null, children: null },
    budget: { amount: null, currency: 'VND', scope: null },
    meta: { field_sources: { 'trip.start_date': 'user', 'trip.end_date': 'inferred' }, field_decisions: {} },
  }
  const checkpoint: ChatCheckpoint = {
    revision: 0, workflow_id: null, episode_id: null, transitions: null, questions: [], trip_request: tripRequest,
  }
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(checkpoint)
  const turn: ChatTurn = {
    ...checkpoint, revision: 1, message_id: 'prompt', conversation_id: 'conversation', role: 'user',
    created_at: '', content: 'Điểm tham quan thứ hai ngày 2 có vé vào cửa không?',
    trip_summary: null, parser_status: 'ready', missing_fields: [], error_code: null, input_id: 'input',
    workflow_status: null, clarification_round: 0, destination_round: 0, remaining_destination_rounds: 0,
    selection_policy: null,
    assistant: { message_id: 'reply', conversation_id: 'conversation', role: 'assistant', created_at: '',
      previous_trip_snapshot: tripRequest, content: '## Thông tin địa điểm — Thác Prenn' },
  }
  vi.mocked(chatApi.send).mockResolvedValue(turn)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(await screen.findByRole('button', { name: 'Đà Lạt' })).toBeTruthy()
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: turn.content } })
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  expect(await screen.findByRole('heading', { name: 'Thác Prenn' })).toBeTruthy()
  expect(screen.queryByRole('article', { name: 'Cập nhật thông tin chuyến đi' })).toBeNull()
  client.clear()
})

it('sends a destination card selection in the current question and removes resolved choices', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([])
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const checkpoint: ChatCheckpoint = {
    revision: 3, workflow_id: 'workflow', episode_id: 'episode', transitions: 6,
    questions: [{ kind: 'destination_choice', question_id: 'choice', episode_id: 'episode', status: 'open',
      question: 'Bạn muốn đi đâu?', fields: ['destination.city'], options: [
        { option_id: 'sea', city: 'Nha Trang', reason: 'Biển và ẩm thực', rank: 2 },
        { option_id: 'mountains', city: 'Đà Lạt', reason: 'Thiên nhiên và cà phê', rank: 1 },
      ] }],
  }
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [
    { role: 'assistant', message_id: 'reply', conversation_id: 'conversation', content: 'Bạn muốn đi đâu?', created_at: '' },
  ])
  client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], checkpoint)
  vi.mocked(chatApi.send).mockResolvedValue({
    ...checkpoint, revision: 4, questions: [], role: 'user', message_id: 'answer', conversation_id: 'conversation',
    content: 'Đà Lạt', created_at: '', input_id: 'input',
    assistant: { role: 'assistant', message_id: 'next', conversation_id: 'conversation', content: 'Đã ghi nhận.', created_at: '' },
    trip_summary: null, parser_status: 'clarifying', missing_fields: [], error_code: null, workflow_status: 'clarifying',
    clarification_round: 0, destination_round: 1, remaining_destination_rounds: 2, selection_policy: null,
  })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(screen.getByText('Thiên nhiên và cà phê')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Chọn Đà Lạt (A)' }))
  expect(chatApi.send).toHaveBeenCalledWith('Đà Lạt', 'conversation', expect.objectContaining({
    destination_option_id: 'mountains', question_id: 'choice', episode_id: 'episode',
    workflow_id: 'workflow', expected_revision: 3,
  }), expect.any(Function))
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Chọn điểm đến' })).toBeNull())
  client.clear()
})

it('shows real daily cost ranges and leaves unknown prices unplotted', () => {
  render(<ChatBudgetChart itinerary={{
    currency: 'VND', budget_cost_categories: ['food', 'accommodation', 'attraction_tickets'],
    days: [
      { day: 1, price_status: 'ESTIMATED', day_total_cost: { min: 100000, max: 200000 } },
      { day: 2, price_status: 'UNKNOWN', day_total_cost: null },
    ],
  }} />)
  const chart = screen.getByRole('region', { name: 'Chi phí theo ngày' })
  expect(chart.textContent).toContain('100.000–200.000 ₫')
  expect(chart.textContent).toContain('Chưa có giá')
  expect(chart.textContent).toContain('chưa gồm di chuyển')
  expect(chart.querySelectorAll('[style*="width"]')).toHaveLength(2)
})

it('shows workspace tabs for the current chat itinerary before it is saved', async () => {
  auth.ready = true
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([])
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const key = ['chat', 'checkpoint', 'test-user', 'conversation']
  const makeSaved = (placeId: string, name: string): SavedItinerary => ({
    place_names: { [placeId]: name },
    details: {
      destination: 'Da Lat', travelers: 2, budget_total_vnd: 5_000_000,
      interests: ['nature'], pace: 'balanced', transport_modes: ['motorbike'],
      constraints: [], place_coordinates: { [placeId]: [11.94, 108.44] },
    },
    itinerary: {
      currency: 'VND', summary: { price_status: 'UNKNOWN', total_cost: null, summary_message: '' },
      days: [{ day: 1, date: '2027-01-03', activities: [{
        place_id: placeId, start_time: '09:00', departure_time: '10:00', arrival_time: '09:00',
        price_status: 'UNKNOWN', estimated_total_cost: null, travel_minutes_from_previous: null,
      }] }],
    },
  })
  const first = makeSaved('first', 'First saved place')
  const second = makeSaved('second', 'Updated saved place')
  const completed: ChatCheckpoint = {
    revision: 1, workflow_id: 'workflow', episode_id: 'episode', transitions: 10, questions: [],
    planning_outcome: 'completed', itinerary_id: 'plan-1', saved_itinerary_id: null, trip_id: 'trip-1',
    itinerary: first.itinerary, itinerary_preview: { place_names: first.place_names, details: first.details },
  }
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [])
  const sidebarTripsKey = ['trips', 'saved', 'test-user', 'itinerary-only']
  client.setQueryData(sidebarTripsKey, [])
  client.setQueryData(key, completed)
  vi.mocked(chatApi.saveTrip).mockResolvedValueOnce({ ...completed, saved_itinerary_id: 'plan-1' })
  vi.mocked(getSavedTrip).mockResolvedValueOnce({ title: 'Da Lat', saved: first, conversationId: 'conversation' })
    .mockResolvedValueOnce({ title: 'Da Lat', saved: second, conversationId: 'conversation' })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(screen.getByRole('tab', { name: 'Itinerary', selected: true })).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'First saved place' })).toBeTruthy()
  expect(screen.getByText('Unsaved itinerary')).toBeTruthy()
  expect(screen.queryByRole('link', { name: 'Edit workspace' })).toBeNull()
  expect(getSavedTrip).not.toHaveBeenCalled()
  expect(chatApi.saveTrip).not.toHaveBeenCalled()
  expect(screen.queryByText('Jump back in')).toBeNull()
  fireEvent.click(screen.getByRole('tab', { name: 'Ideas' }))
  expect(await screen.findByRole('heading', { name: 'Yersin Park' })).toBeTruthy()
  fireEvent.click(screen.getAllByRole('button', { name: 'Add to itinerary' })[0])
  expect((screen.getByRole('textbox', { name: 'Ask anything else' }) as HTMLTextAreaElement).value).toContain('Hãy bổ sung địa điểm')
  fireEvent.click(screen.getByRole('tab', { name: 'Trip preferences' }))
  expect(screen.getByText('nature')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab', { name: 'Map' }))
  expect(screen.getByTitle('Map of First saved place')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
  expect(screen.getByRole('button', { name: 'View details for First saved place' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save as trip' }))
  expect(await screen.findByText('Saved trip')).toBeTruthy()
  expect(screen.getByRole('tab', { name: 'Calendar', selected: true })).toBeTruthy()
  expect(client.getQueryState(sidebarTripsKey)?.isInvalidated).toBe(true)
  fireEvent.click(screen.getByRole('tab', { name: 'Itinerary' }))
  const revised = {
    ...completed, revision: 2, itinerary_id: 'plan-2', itinerary: second.itinerary, saved_itinerary_id: 'plan-1',
    itinerary_preview: { place_names: second.place_names, details: second.details },
  }
  act(() => client.setQueryData(key, revised))
  expect(await screen.findByRole('heading', { name: 'Updated saved place' })).toBeTruthy()
  expect(screen.getByText('Unsaved itinerary')).toBeTruthy()
  expect(getSavedTrip).toHaveBeenCalledTimes(1)
  vi.mocked(chatApi.saveTrip).mockResolvedValueOnce({ ...revised, saved_itinerary_id: 'plan-2' })
  fireEvent.click(await screen.findByRole('button', { name: 'Save updated itinerary' }))
  expect(await screen.findByText('Saved trip')).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Updated saved place' })).toBeTruthy()
  expect(screen.queryByRole('heading', { name: 'First saved place' })).toBeNull()
  client.clear()
})

it('loads the saved trip workspace when reopening an already saved conversation', async () => {
  auth.ready = true
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([{
    conversation_id: 'existing-chat', title: 'Da Lat planning', trip_id: 'existing-trip',
    trip_title: 'Da Lat', saved_itinerary_id: 'saved-plan', start_date: '2027-01-03', end_date: '2027-01-03',
  }])
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockRejectedValue(new Error('Checkpoint temporarily unavailable'))
  vi.mocked(getSavedTrip).mockResolvedValue({
    title: 'Da Lat', conversationId: 'existing-chat',
    saved: { place_names: {}, itinerary: { currency: 'VND', days: [],
      summary: { summary_message: '', price_status: 'UNKNOWN', total_cost: null } } },
  })
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=existing-chat']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(await screen.findByRole('tab', { name: 'Itinerary' })).toBeTruthy()
  expect(screen.getByRole('tab', { name: 'Ideas' })).toBeTruthy()
  expect(getSavedTrip).toHaveBeenCalledWith('existing-trip', 'test-user', expect.any(AbortSignal))
  expect(screen.queryByText('Jump back in')).toBeNull()
  client.clear()
})

it('opens a new chat draft without creating a conversation in the database', () => {
  const client = new QueryClient()
  const navigate = vi.fn()
  render(<QueryClientProvider client={client}>
    <MemoryRouter><ChatsOverlay onNavigate={navigate} /></MemoryRouter>
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'New chat' }))
  expect(navigate).toHaveBeenCalledWith('/chats')
  expect(chatApi.create).not.toHaveBeenCalled()
  client.clear()
})

it('shows the welcome screen for a newly created empty conversation', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue({
    revision: 0, workflow_id: null, episode_id: null, transitions: null, questions: [],
  })
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=new-conversation']}>
      <ChatsHome />
    </MemoryRouter>
  </QueryClientProvider>)
  expect(await screen.findByRole('heading', { name: 'Where to today, An?' })).toBeTruthy()
  expect(screen.getByRole('textbox', { name: 'Ask anything else' })).toBeTruthy()
  client.clear()
})

it('renames a chat and deletes it only after confirmation', async () => {
  const client = new QueryClient()
  const key = ['chat', 'conversations', 'test-user']
  client.setQueryData(key, [{ conversation_id: 'conversation', title: 'Original title' }])
  const onDeleted = vi.fn()
  vi.mocked(chatApi.rename).mockResolvedValue({ conversation_id: 'conversation', title: 'Da Lat' })
  vi.mocked(chatApi.delete).mockResolvedValue(undefined)
  render(<QueryClientProvider client={client}>
    <ConversationActions conversationId="conversation" title="Original title" showTitle onDeleted={onDeleted} />
  </QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'Rename chat' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Chat name' }), { target: { value: 'Da Lat' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(client.getQueryData(key)).toEqual([{ conversation_id: 'conversation', title: 'Da Lat' }]))
  expect(chatApi.rename).toHaveBeenCalledWith('conversation', 'Da Lat')
  fireEvent.click(screen.getByRole('button', { name: 'Chat options for Original title' }))
  fireEvent.click(screen.getByRole('button', { name: 'Delete', exact: true }))
  expect(chatApi.delete).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Delete chat', exact: true }))
  await waitFor(() => expect(onDeleted).toHaveBeenCalledOnce())
  expect(client.getQueryData(key)).toEqual([])
  client.clear()
})

it('only saves a completed itinerary on explicit confirmation and shows the saved trip link', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const key = ['chat', 'checkpoint', 'test-user', 'conversation']
  const completed: ChatCheckpoint = {
    revision: 5, workflow_id: 'workflow', episode_id: 'episode', transitions: 10, questions: [],
    planning_outcome: 'completed', itinerary_id: 'plan-1', saved_itinerary_id: null, trip_id: 'trip-1',
    itinerary: {
      currency: 'VND', days: [],
      summary: { price_status: 'UNKNOWN', total_cost: null, summary_message: '' },
    },
  }
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [])
  client.setQueryData(key, completed)
  vi.mocked(chatApi.saveTrip).mockResolvedValue({ ...completed, saved_itinerary_id: 'plan-1' })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  expect(chatApi.saveTrip).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Save as trip' }))
  await waitFor(() => expect(chatApi.saveTrip).toHaveBeenCalledWith('conversation', 'plan-1', 5))
  expect((await screen.findByRole('link', { name: 'Saved · View trip' })).getAttribute('href')).toBe('/trips/trip-1')
  expect(screen.queryByRole('button', { name: 'Save as trip' })).toBeNull()
  act(() => client.setQueryData(key, { ...completed, revision: 6, itinerary_id: 'plan-2', saved_itinerary_id: 'plan-1' }))
  expect(await screen.findByRole('button', { name: 'Save updated itinerary' })).toBeTruthy()
  expect(chatApi.saveTrip).toHaveBeenCalledTimes(1)
  client.clear()
})

it('renders assistant Markdown while keeping user messages as plain text', () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const content = [
    '## Thông tin chuyến đi',
    '',
    '📍 **Điểm đến:** Đà Lạt',
    '',
    '💰 **Ngân sách:** 5.000.000 VND',
    '',
    '1. Chọn ngày khởi hành',
    '2. Xác nhận số khách',
    '',
    '| Thời gian | Sở thích |',
    '| --- | --- |',
    '| 3 ngày | Thiên nhiên |',
    '',
    'Bạn định khởi hành ngày nào?',
    'Mình sẽ lên lịch sau khi có ngày đi.',
  ].join('\n')
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [
    { role: 'user', message_id: 'request', conversation_id: 'conversation',
      content: '**Đà Lạt**', created_at: '2026-12-18T12:00:00Z' },
    { role: 'assistant', message_id: 'reply', conversation_id: 'conversation',
      content, created_at: '2026-12-18T12:00:01Z' },
  ])
  client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], { revision: 1, questions: [] })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  const reply = screen.getByRole('article', { name: 'Phản hồi từ Travelio' })
  expect(within(reply).getByRole('heading', { name: 'Thông tin chuyến đi' })).toBeTruthy()
  expect(within(reply).queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  expect(within(reply).getByText('Điểm đến:').parentElement?.textContent).toContain('Đà Lạt')
  expect(within(reply).getByText('Ngân sách:').parentElement?.textContent).toContain('5.000.000 VND')
  expect(within(reply).getAllByRole('listitem')).toHaveLength(2)
  expect(within(reply).getByRole('cell', { name: '3 ngày' })).toBeTruthy()
  expect(reply.querySelector('br')).toBeTruthy()
  expect(reply.textContent).not.toContain('**')
  expect(screen.getByRole('article', { name: 'Tin nhắn của bạn' }).textContent).toBe('**Đà Lạt**')
  client.clear()
})

it.each(['message text', 'turn receipt', 'current checkpoint'])(
  'shows daily tables and cost notes from the %s', (source) => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const content = [
    'Mình đã ghi nhận yêu cầu đi Đà Lạt.',
    '',
    'Lịch trình chuyến đi',
    'Lưu trú 2 đêm tại Gia Khanh Hotel.',
    '',
    'Ngày 1 · 20/12/2026',
    'Chi phí linh hoạt · 180.000–240.000 VND',
    'Điểm xuất phát · Gia Khanh Hotel',
    '• 07:00–11:00 · Tham quan tại Núi Lang Biang · Chi phí: 180.000–240.000 VND',
    '• 19:54–20:09 · Nhận phòng tại Gia Khanh Hotel',
    '20:09 · Đến Gia Khanh Hotel',
    '',
    'Ngày 2 · 21/12/2026',
    'Không có hoạt động được xếp lịch.',
    'Điểm kết thúc · Gia Khanh Hotel',
    '',
    'Chi phí ước tính trong phạm vi ngân sách (chưa bao gồm chi phí di chuyển) · 2.000.000–2.500.000 VND',
    'Tình trạng phòng chưa được xác nhận.',
  ].join('\n')
  const planId = source === 'message text' ? undefined : 'itinerary-1'
  const tripSnapshot = {
    destination: { city: 'Đà Lạt', destination_source: 'user' },
    trip: { start_date: '2026-12-20', end_date: null, duration_days: null },
    travelers: { adults: 3, children: 0 },
    budget: { amount: null, currency: 'VND', scope: null },
    meta: { field_sources: { 'trip.start_date': 'user', 'travelers.adults': 'user' }, field_decisions: {} },
  }
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [
    { role: 'user', message_id: 'request', conversation_id: 'conversation',
      content: 'Lên lịch Đà Lạt giúp mình.', created_at: '2026-12-18T12:00:00Z' },
    { role: 'assistant', message_id: 'plan', conversation_id: 'conversation',
      content: planId ? 'Mình đã lên lịch trình Đà Lạt.\n\n- Ngày 1: 07:00 Núi Lang Biang' : content,
      itinerary_id: planId,
      itinerary_display: source === 'turn receipt' ? content.slice(content.indexOf('Lịch trình chuyến đi')) : undefined,
      trip_snapshot: source === 'message text' ? undefined : tripSnapshot,
      previous_trip_snapshot: source === 'current checkpoint' ? tripSnapshot : undefined,
      created_at: '2026-12-18T12:00:01Z' },
  ])
  client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], {
    revision: 1, workflow_id: 'workflow', episode_id: 'episode', transitions: 10, questions: [],
    itinerary_id: planId, planning_outcome: planId ? 'completed' : undefined,
    itinerary_display: source === 'current checkpoint' ? content : undefined,
    itinerary: planId ? {
      currency: 'VND', summary: { price_status: 'ESTIMATED', total_cost: null, summary_message: '' },
      days: [{ day: 1, date: '2026-12-20', day_total_cost: { min: 2_000_000, max: 2_500_000 }, activities: [] }],
    } : undefined,
  })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  const itineraryHeading = screen.getByRole('heading', { name: 'Lịch trình chuyến đi' })
  expect(screen.getByRole('table').textContent).toContain('07:00–11:00')
  expect(screen.getByRole('cell', { name: 'Núi Lang Biang Tham quan' })).toBeTruthy()
  expect(screen.getByRole('columnheader', { name: 'Chi phí dự kiến' })).toBeTruthy()
  expect(screen.getByRole('row', { name: /Núi Lang Biang/ }).textContent).toContain('180.000–240.000 VND')
  expect(screen.getByRole('row', { name: /Gia Khanh Hotel/ }).textContent).toContain('Chưa có giá')
  expect(screen.getByRole('region', { name: 'Ngày 1 · 20/12/2026' }).textContent)
    .toContain('Chi phí linh hoạt · 180.000–240.000 VND')
  expect(screen.getByRole('region', { name: 'Ngày 2 · 21/12/2026' }).textContent)
    .toContain('Không có hoạt động được xếp lịch.')
  if (source === 'message text') expect(screen.getByText('Mình đã ghi nhận yêu cầu đi Đà Lạt.')).toBeTruthy()
  else expect(screen.getByText('Mình đã lên lịch trình Đà Lạt.')).toBeTruthy()
  expect(screen.getByRole('article', { name: 'Tin nhắn của bạn' }).textContent).toContain('Lên lịch Đà Lạt giúp mình.')
  expect(screen.getByText('2.000.000–2.500.000 VND')).toBeTruthy()
  expect(screen.getByText('Tình trạng phòng chưa được xác nhận.')).toBeTruthy()
  if (source !== 'turn receipt') {
    expect(screen.queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  } else {
    const overview = screen.getByRole('region', { name: 'Chuyến đi hiện tại' })
    expect(overview.compareDocumentPosition(itineraryHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  }
  if (planId) expect(screen.getByRole('region', { name: 'Chi phí theo ngày' })).toBeTruthy()
  client.clear()
})

it('keeps each itinerary and budget at its planning turn when a follow-up just asks for information', async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const historyKey = ['chat', 'messages', 'test-user', 'conversation']
  const checkpointKey = ['chat', 'checkpoint', 'test-user', 'conversation']
  const display = (place: string) => [
    'Lịch trình chuyến đi', 'Ngày 1 · 03/01/2027', `• 09:00–10:00 · Tham quan tại ${place}`,
  ].join('\n')
  const firstBudget = { currency: 'VND', days: [{ day: 1, day_total_cost: { min: 100000, max: 100000 } }] }
  const newBudget = { currency: 'VND', days: [{ day: 1, day_total_cost: { min: 200000, max: 200000 } }] }
  const message = { conversation_id: 'conversation', role: 'assistant' as const, created_at: '' }
  const first = {
    ...message, message_id: 'first-plan', content: 'Mình đã tạo lịch trình.',
    itinerary_id: 'plan-1', itinerary_display: display('Hồ Than Thở'), itinerary_budget: firstBudget,
  }
  const revised = {
    ...message, message_id: 'revised-plan', content: 'Mình đã cập nhật lịch trình.',
    itinerary_id: 'plan-2', itinerary_display: display('Thác Prenn'), itinerary_budget: newBudget,
  }
  const current: ChatCheckpoint = {
    revision: 2, workflow_id: 'workflow', episode_id: 'episode', transitions: 1, questions: [],
    planning_outcome: 'completed', itinerary_id: 'plan-2', itinerary_display: revised.itinerary_display,
    itinerary: {
      ...newBudget, days: [{ ...newBudget.days[0], date: '2027-01-03', activities: [] }],
      summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: newBudget.days[0].day_total_cost },
    },
  }
  const lookup: ChatTurn = {
    ...current, revision: 3, message_id: 'price-question', conversation_id: 'conversation',
    role: 'user', content: 'Điểm tham quan thứ hai ngày 2 có vé vào cửa không?', created_at: '',
    assistant: { ...message, message_id: 'price-answer',
      content: '## Thông tin địa điểm — Thác Prenn\n\nCó. Vé tham khảo 50.000 VND/người.' },
    trip_summary: null, parser_status: 'ready', missing_fields: [], error_code: null, input_id: 'input',
    workflow_status: 'completed', clarification_round: 0, destination_round: 0, remaining_destination_rounds: 0,
    selection_policy: null,
  }
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.send).mockResolvedValue(lookup)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  client.setQueryData(historyKey, [first, revised])
  client.setQueryData(checkpointKey, current)
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: lookup.content } })
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  const answer = await screen.findByText('Có. Vé tham khảo 50.000 VND/người.')
  const replies = screen.getAllByRole('article', { name: 'Phản hồi từ Travelio' })
  const charts = screen.getAllByRole('region', { name: 'Chi phí theo ngày' })
  expect(replies).toHaveLength(3)
  expect(charts).toHaveLength(2)
  expect(within(replies[0]).getByText(first.content)).toBeTruthy()
  expect(within(replies[1]).getByText(revised.content)).toBeTruthy()
  expect(replies[0].nextElementSibling).toBe(charts[0])
  expect(replies[1].nextElementSibling).toBe(charts[1])
  expect(charts[0].textContent).toContain('100.000 ₫')
  expect(charts[1].textContent).toContain('200.000 ₫')
  expect(within(replies[2]).getByRole('heading', { name: 'Thác Prenn' })).toBeTruthy()
  expect(replies[2].contains(answer)).toBe(true)
  expect(within(replies[2]).queryByRole('region', { name: 'Lịch trình chuyến đi' })).toBeNull()
  expect(replies[2].nextElementSibling?.textContent).toBe('')
  client.clear()
})

it.each(['Dùng vé tham quan cơ bản', 'Chưa biết'])('answers the existing garden ticket question with %s', async (label) => {
  vi.stubGlobal('crypto', { randomUUID: () => 'fixture-uuid' })
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const previousQuestion = 'Bạn có thể xác nhận mức giá trong biểu phí, dịch vụ sẽ sử dụng tại Đồi Mộng Mơ không? Điều kiện công bố: Một lượt ngắm cảnh/chụp ảnh cơ bản của người lớn, tách thuê đồ, đồ uống gọi thêm và xe đưa đón. Chỉ cộng một lần cho cùng vé và cùng khách.'
  const fields = ['rate_index', 'service_scope']
  vi.mocked(chatApi.history).mockResolvedValue([{
    role: 'assistant', message_id: 'message', conversation_id: 'conversation',
    content: previousQuestion, created_at: '2026-12-18T12:57:31Z',
  }])
  vi.mocked(chatApi.checkpoint).mockResolvedValue({
    revision: 3, input_revision: 0, workflow_id: 'workflow', episode_id: 'episode', transitions: 11,
    questions: [{
      question_id: 'ticket-question', episode_id: 'episode', status: 'open',
      question: previousQuestion, fields, options: [],
      interaction: {
        question_id: 'ticket-question', input_revision: 0, issue: 'PRICE_FACTS', fields, current_values: {},
        evidence: { place_id: 'garden', tariff_fingerprint: 'tariff', service_scopes: ['scenic_garden_admission'], rate_indexes: [] },
        options: [
          { option_id: 'decline', label: 'Giữ nguyên', action: { kind: 'decline' } },
          { option_id: 'unknown', label: 'Chưa biết', action: { kind: 'unknown' } },
        ],
      },
    }],
  })
  vi.mocked(chatApi.send).mockRejectedValue(new Error('Fixture ends after submission'))
  const client = new QueryClient()
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByText(/Bạn muốn dùng vé tham quan cơ bản tại Đồi Mộng Mơ chứ\?/)
  expect(screen.queryByRole('combobox', { name: 'Dịch vụ' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Giữ nguyên' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: label, exact: true }))
  const unknown = label === 'Chưa biết'
  await waitFor(() => expect(chatApi.send).toHaveBeenCalledWith(
    label, 'conversation', expect.objectContaining({
      planning_answer: {
        question_id: 'ticket-question', expected_input_revision: 0, option_id: unknown ? 'unknown' : undefined,
        action: unknown ? { kind: 'unknown' } : {
          kind: 'confirm_price_facts', place_id: 'garden', tariff_fingerprint: 'tariff',
          selection: { service_scope: 'scenic_garden_admission' },
        },
      },
    }), expect.any(Function),
  ))
  await screen.findByRole('alert')
  client.clear()
})

it('submits the rebound question with the latest revisions and removes superseded controls', async () => {
  vi.stubGlobal('crypto', { randomUUID: () => 'fixture-uuid' })
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const initial: ChatCheckpoint = {
    revision: 3, input_revision: 0, workflow_id: 'workflow', episode_id: 'episode', transitions: 8,
    phase: 'WAITING_USER', questions: [{
      question_id: 'age-question', episode_id: 'episode', status: 'open',
      question: 'Xác nhận tuổi', fields: ['travelers.children_ages'], options: [],
      interaction: {
        question_id: 'age-question', input_revision: 0, issue: 'PRICE_FACTS',
        fields: ['travelers.children_ages'], current_values: { 'travelers.children_ages': [6, 10] },
        evidence: { place_id: 'museum', tariff_fingerprint: 'tariff' }, options: [],
      },
    }],
  }
  vi.mocked(chatApi.checkpoint).mockResolvedValue(initial)
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.send).mockImplementation(async () => {
    throw new Error('Checkpoint changed')
  })
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByLabelText('Tuổi của từng trẻ')

  const [question] = initial.questions
  const rebound: ChatCheckpoint = {
    ...initial, revision: 4, input_revision: 1, transitions: 9,
    questions: [{ ...question, interaction: { ...question.interaction!, input_revision: 1,
      options: [{ option_id: 'unknown', label: 'Chưa rõ tuổi', action: { kind: 'unknown' } }] } }],
  }
  const superseded: ChatCheckpoint = { ...rebound, revision: 5, questions: [] }
  vi.mocked(chatApi.checkpoint).mockResolvedValue(superseded)
  act(() => client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], rebound))
  await screen.findByRole('button', { name: 'Chưa rõ tuổi' })
  fireEvent.change(screen.getByLabelText('Tuổi của từng trẻ'), { target: { value: '7, 12' } })
  fireEvent.click(screen.getByRole('button', { name: 'Xác nhận', exact: true }))

  await waitFor(() => expect(chatApi.send).toHaveBeenCalledWith(
    expect.any(String), 'conversation', expect.objectContaining({
      workflow_id: 'workflow', episode_id: 'episode', question_id: 'age-question',
      expected_revision: 4, expected_input_revision: 1, expected_transitions: 9,
      planning_answer: {
        question_id: 'age-question', expected_input_revision: 1, option_id: undefined,
        action: { kind: 'confirm_request_patch',
          changes: [{ field: 'travelers.children_ages', previous: [6, 10], value: [7, 12] }] },
      },
    }), expect.any(Function),
  ))
  await waitFor(() => expect(screen.queryByLabelText('Tuổi của từng trẻ')).toBeNull())
  client.clear()
})

it.each(['Xác nhận', 'Chưa biết'])('shows the simplified room question and supports %s', async (button) => {
  vi.stubGlobal('crypto', { randomUUID: () => 'fixture-uuid' })
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const previousQuestion = 'Bạn dự định phân số khách trong từng phòng tại Mercure Da Lat Resort thế nào để ước tính chi phí? Planning estimate only.'
  vi.mocked(chatApi.history).mockResolvedValue([{
    role: 'assistant', message_id: 'message', conversation_id: 'conversation',
    content: previousQuestion, created_at: '2026-12-17T06:00:00Z',
  }])
  vi.mocked(chatApi.checkpoint).mockResolvedValue({
    revision: 3, input_revision: 0, workflow_id: 'workflow', episode_id: 'episode', transitions: 8,
    questions: [{
      question_id: 'room-question', episode_id: 'episode', status: 'open',
      question: previousQuestion, fields: ['room_occupancies'], options: [],
      interaction: {
        question_id: 'room-question', input_revision: 0, issue: 'PRICE_FACTS',
        fields: ['room_occupancies'], current_values: {},
        evidence: { place_id: 'hotel', tariff_fingerprint: 'tariff' },
        options: [
          { option_id: 'decline', label: 'Giữ nguyên', action: { kind: 'decline' } },
          { option_id: 'unknown', label: 'Chưa biết', action: { kind: 'unknown' } },
        ],
      },
    }],
  })
  vi.mocked(chatApi.send).mockRejectedValue(new Error('Fixture ends after submission'))
  const client = new QueryClient()
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByText('Bạn dự định phân bao nhiêu khách trong từng phòng khi ở khách sạn', { exact: true })
  expect(screen.queryByText(/Planning estimate only/)).toBeNull()
  expect(screen.queryByRole('button', { name: 'Giữ nguyên' })).toBeNull()
  if (button === 'Xác nhận') {
    fireEvent.change(screen.getByRole('textbox', { name: 'Số khách mỗi phòng' }), { target: { value: '2' } })
  }
  fireEvent.click(screen.getByRole('button', { name: button, exact: true }))
  const action = button === 'Chưa biết' ? { kind: 'unknown' } : {
    kind: 'confirm_price_facts', place_id: 'hotel', tariff_fingerprint: 'tariff', selection: { room_occupancies: [2] },
  }
  await waitFor(() => expect(chatApi.send).toHaveBeenCalledWith(
    expect.any(String), 'conversation', expect.objectContaining({
      planning_answer: { question_id: 'room-question', expected_input_revision: 0,
        option_id: button === 'Chưa biết' ? 'unknown' : undefined, action },
    }), expect.any(Function),
  ))
  await screen.findByRole('alert')
  client.clear()
})

const panelItinerary = (placeId: string, name: string) => ({
  itinerary_id: `plan-${placeId}`,
  itinerary_preview: { place_names: { [placeId]: name } },
  itinerary: {
    currency: 'VND', summary: { price_status: 'UNKNOWN' as const, total_cost: null, summary_message: '' },
    days: [{ day: 1, date: '2027-01-03', activities: [{
      place_id: placeId, start_time: '09:00', departure_time: '10:00', arrival_time: '09:00',
      price_status: 'UNKNOWN' as const, estimated_total_cost: null, travel_minutes_from_previous: null,
    }] }],
  },
})
const panelBase: ChatCheckpoint = { revision: 1, workflow_id: 'workflow', episode_id: 'episode', transitions: 1, questions: [] }
const routeMessage = (conversationId: string) => ({
  message_id: `route-${conversationId}`, conversation_id: conversationId, role: 'assistant' as const, content: 'Ô tô: khoảng 5 phút', created_at: '',
  route_result: { status: 'COMPLETED', stops: [{ place_id: 'a', name: 'A', latitude: 11.9, longitude: 108.4 }, { place_id: 'b', name: 'B', latitude: 11.8, longitude: 108.5 }],
    options: [{ mode: 'car', distance_m: 1000, duration_minutes: 5, estimated: true, legs: [
      { from_place_id: 'a', to_place_id: 'b', distance_m: 1000, duration_minutes: 5, method: 'HAVERSINE', geometry: null }] }] },
}) as unknown as Awaited<ReturnType<typeof chatApi.history>>[number]

function openPanel(id: string) {
  auth.ready = true
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([])
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } })
  const view = render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[`/chats?conversation_id=${id}`]}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  return { client, view }
}

it('keeps the last completed itinerary and open tab until a newer itinerary completes', async () => {
  const first = panelItinerary('first', 'First place')
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue({ ...panelBase, planning_outcome: 'completed', ...first })
  const { client } = openPanel('conversation')
  expect(await screen.findByRole('heading', { name: 'First place' })).toBeTruthy()
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))

  const reply = async (text: string, changes: Partial<ChatTurn>) => {
    let complete!: (turn: ChatTurn) => void
    vi.mocked(chatApi.send).mockImplementationOnce(() => new Promise((resolve) => { complete = resolve }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Ask anything else' }), { target: { value: text } })
    fireEvent.submit(screen.getByRole('textbox', { name: 'Ask anything else' }).closest('form')!)
    expect(screen.getByRole('tab', { name: 'Calendar', selected: true })).toBeTruthy()
    const revision = client.getQueryData<ChatCheckpoint>(['chat', 'checkpoint', 'test-user', 'conversation'])!.revision + 1
    const message = { conversation_id: 'conversation', created_at: '' }
    await act(async () => complete({ ...panelBase, ...message, message_id: `u${revision}`, role: 'user', content: text, revision,
      trip_summary: null, assistant: { ...message, message_id: `a${revision}`, role: 'assistant', content: 'Reply' }, ...changes } as ChatTurn))
  }
  const place = (name: string) => screen.queryByRole('button', { name: `View details for ${name}` })
  for (const [text, changes] of [
    ['failed plan', { planning_outcome: 'infeasible', itinerary: null, itinerary_id: null }],
    ['missing data', { planning_outcome: null }],
  ] as [string, Partial<ChatTurn>][]) {
    await reply(text, changes)
    expect(place('First place')).toBeTruthy()
    expect(screen.queryByText('Ước tính tuyến đường')).toBeNull()
    expect(screen.queryByText('Jump back in')).toBeNull()
  }
  await reply('new plan', { planning_outcome: 'completed', ...panelItinerary('second', 'Second place') })
  expect(place('Second place')).toBeTruthy()
  expect(place('First place')).toBeNull()
  expect(screen.getByRole('tab', { name: 'Calendar', selected: true })).toBeTruthy()
  client.clear()
})

it('switches between the route map and the itinerary without losing the itinerary or its open tab', async () => {
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue({ ...panelBase, planning_outcome: 'completed', ...panelItinerary('first', 'First place') })
  const { client } = openPanel('conversation')
  expect(await screen.findByRole('heading', { name: 'First place' })).toBeTruthy()
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))

  let revision = 1
  const reply = async (changes: Partial<ChatTurn>) => {
    revision += 1
    const message = { conversation_id: 'conversation', created_at: '' }
    vi.mocked(chatApi.send).mockResolvedValueOnce({ ...panelBase, ...message, message_id: `u${revision}`, role: 'user',
      content: 'Next', revision, trip_summary: null,
      assistant: { ...message, message_id: `a${revision}`, role: 'assistant', content: 'Reply' }, ...changes } as ChatTurn)
    const input = screen.getByRole('textbox', { name: 'Ask anything else' })
    fireEvent.change(input, { target: { value: 'Next' } })
    await act(async () => { fireEvent.submit(input.closest('form')!) })
  }
  const route = (id: string, stop: string, status = 'COMPLETED') => {
    const message = routeMessage('conversation')
    const result = message.route_result!
    return { assistant: { ...message, message_id: id, route_result: { ...result, status,
      stops: [result.stops[0], { ...result.stops[1], name: stop }] } } } as Partial<ChatTurn>
  }
  const expectRoute = (stop: string) => {
    expect(screen.getByRole('heading', { name: 'Ước tính tuyến đường' })).toBeTruthy()
    expect(screen.getByText(`A → ${stop}`)).toBeTruthy()
    expect(screen.queryByRole('tab')).toBeNull()
  }
  const expectItinerary = (name: string) => {
    expect(screen.queryByText('Ước tính tuyến đường')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Back to itinerary' })).toBeNull()
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['Itinerary', 'Ideas', 'Trip preferences', 'Calendar', 'Map'])
    expect(screen.getByRole('tab', { name: 'Calendar', selected: true })).toBeTruthy()
    expect(screen.getByRole('button', { name: `View details for ${name}` })).toBeTruthy()
  }
  const back = () => fireEvent.click(screen.getByRole('button', { name: 'Back to itinerary' }))

  await reply(route('failed-route', 'X', 'FAILED'))
  expectItinerary('First place')
  await reply(route('route-1', 'B'))
  expectRoute('B')
  await reply(route('route-2', 'C'))
  expectRoute('C')
  back()
  expectItinerary('First place')

  await reply({})
  expectItinerary('First place')
  await reply(route('route-3', 'D'))
  expectRoute('D')
  await reply({ planning_outcome: 'infeasible', itinerary: null, itinerary_id: null })
  back()
  expectItinerary('First place')

  await reply(route('route-4', 'E'))
  expectRoute('E')
  await reply({ planning_outcome: 'completed', ...panelItinerary('second', 'Second place') })
  expectItinerary('Second place')
  client.clear()
})

it('restores the last completed itinerary on reload and never shares it with another conversation', async () => {
  vi.mocked(chatApi.history).mockImplementation(async (id) => [routeMessage(id)])
  vi.mocked(chatApi.checkpoint).mockImplementation(async (id) => id === 'planned'
    ? { ...panelBase, planning_outcome: 'infeasible', latest_itinerary: panelItinerary('first', 'First place') } : panelBase)
  const planned = openPanel('planned')
  expect(await screen.findByRole('heading', { name: 'First place' })).toBeTruthy()
  expect(screen.queryByText('Ước tính tuyến đường')).toBeNull()
  planned.view.unmount()
  const other = openPanel('other')
  expect(await screen.findByText('Ước tính tuyến đường')).toBeTruthy()
  expect(screen.queryByText('First place')).toBeNull()
  expect(screen.queryByRole('button', { name: 'Back to itinerary' })).toBeNull()
  other.client.clear(); planned.client.clear()
})

it('saves the displayed itinerary after the latest turn failed', async () => {
  const displayed = { ...panelBase, revision: 4, trip_id: 'trip-1', planning_outcome: 'infeasible' as const,
    saved_itinerary_id: null, latest_itinerary: panelItinerary('first', 'First place') }
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(displayed)
  vi.mocked(chatApi.saveTrip).mockClear()
  vi.mocked(chatApi.saveTrip).mockResolvedValueOnce({ ...displayed, saved_itinerary_id: 'plan-first' })
  vi.mocked(getSavedTrip).mockResolvedValueOnce({ title: 'Da Lat', conversationId: 'conversation',
    saved: { ...displayed.latest_itinerary.itinerary_preview, itinerary: displayed.latest_itinerary.itinerary } })
  const { client } = openPanel('conversation')
  expect(await screen.findByRole('heading', { name: 'First place' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Save as trip' }))
  expect(await screen.findByRole('link', { name: 'Saved · View trip' })).toBeTruthy()
  expect(chatApi.saveTrip).toHaveBeenCalledExactlyOnceWith('conversation', 'plan-first', 4)
  expect(screen.queryByRole('button', { name: 'Save as trip' })).toBeNull()
  expect(screen.getByRole('heading', { name: 'First place' })).toBeTruthy()
  client.clear()
})

it('shows discovery only when the conversation has no completed itinerary', async () => {
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValueOnce(panelBase)
  const empty = openPanel('empty')
  expect(await screen.findByText('Jump back in')).toBeTruthy()
  empty.view.unmount()
  vi.mocked(chatApi.checkpoint).mockRejectedValueOnce(new Error('Offline'))
  const unknown = openPanel('unknown')
  expect(await screen.findByText('Could not check the trip linked to this chat.')).toBeTruthy()
  expect(screen.queryByText('Jump back in')).toBeNull()
  empty.client.clear(); unknown.client.clear()
})
