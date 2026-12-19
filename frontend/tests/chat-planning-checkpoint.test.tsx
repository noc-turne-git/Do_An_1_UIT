import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatsHome } from '../src/features/chat/components/ChatsHome'
import { ConversationActions } from '../src/features/chat/components/ConversationActions'
import { ChatsOverlay } from '../src/features/chat/components/ChatsOverlay'
import { chatApi, type ChatCheckpoint } from '../src/features/chat/services/chatApi'
import { getSavedTrip, type SavedItinerary } from '../src/features/itinerary/services/itineraryService'

const auth = vi.hoisted(() => ({ ready: false }))
vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string; firstName: string; lastName: string }; ready: boolean }) => unknown) =>
    select({ user: { id: 'test-user', firstName: 'An', lastName: '' }, ready: auth.ready }),
}))
vi.mock('../src/features/itinerary/services/itineraryService', () => ({ getSavedTrip: vi.fn() }))
vi.mock('../src/features/chat/services/chatApi', () => ({
  chatApi: { checkpoint: vi.fn(), history: vi.fn(), send: vi.fn(), saveTrip: vi.fn(), rename: vi.fn(), delete: vi.fn(), list: vi.fn(), create: vi.fn() },
}))
vi.mock('../src/features/place/hooks/usePlaces', () => ({
  useSavedPlaceCollection: () => ({
    places: [{ id: 'saved-place', name: 'Yersin Park', location: 'Da Lat', category: 'Park' }],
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

it('opens the saved trip workspace in chat and refreshes it only after saving a new itinerary', async () => {
  auth.ready = true
  HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.mocked(chatApi.list).mockResolvedValue([])
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const key = ['chat', 'checkpoint', 'test-user', 'conversation']
  const makeSaved = (placeId: string, name: string): SavedItinerary => ({
    place_names: { [placeId]: name },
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
    itinerary: first.itinerary,
  }
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [])
  client.setQueryData(key, completed)
  vi.mocked(chatApi.saveTrip).mockResolvedValueOnce({ ...completed, saved_itinerary_id: 'plan-1' })
  vi.mocked(getSavedTrip).mockResolvedValueOnce({ title: 'Da Lat', saved: first, conversationId: 'conversation' })
    .mockResolvedValueOnce({ title: 'Da Lat', saved: second, conversationId: 'conversation' })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}><ChatsHome /></MemoryRouter>
  </QueryClientProvider>)
  expect(screen.queryByRole('tab', { name: 'Itinerary' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Save as trip' }))
  expect(await screen.findByRole('heading', { name: 'First saved place' })).toBeTruthy()
  expect(screen.queryByText('Jump back in')).toBeNull()
  fireEvent.click(screen.getByRole('tab', { name: 'Ideas' }))
  expect(await screen.findByRole('heading', { name: 'Yersin Park' })).toBeTruthy()
  fireEvent.click(screen.getAllByRole('button', { name: 'Add to itinerary' })[0])
  expect((screen.getByRole('textbox', { name: 'Ask anything else' }) as HTMLTextAreaElement).value).toContain('Hãy bổ sung địa điểm')
  fireEvent.click(screen.getByRole('tab', { name: 'Itinerary' }))
  const revised = { ...completed, revision: 2, itinerary_id: 'plan-2', itinerary: second.itinerary, saved_itinerary_id: 'plan-1' }
  act(() => client.setQueryData(key, revised))
  expect(screen.getByRole('heading', { name: 'First saved place' })).toBeTruthy()
  expect(getSavedTrip).toHaveBeenCalledTimes(1)
  vi.mocked(chatApi.saveTrip).mockResolvedValueOnce({ ...revised, saved_itinerary_id: 'plan-2' })
  fireEvent.click(await screen.findByRole('button', { name: 'Save updated itinerary' }))
  expect(await screen.findByRole('heading', { name: 'Updated saved place' })).toBeTruthy()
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

it('shows a saved itinerary as daily tables without losing the surrounding chat or cost notes', () => {
  HTMLElement.prototype.scrollIntoView = vi.fn()
  const content = [
    'Mình đã ghi nhận yêu cầu đi Đà Lạt.',
    '',
    'Lịch trình chuyến đi',
    'Lưu trú 2 đêm tại Gia Khanh Hotel.',
    '',
    'Ngày 1 · 20/12/2026',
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
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  client.setQueryData(['chat', 'messages', 'test-user', 'conversation'], [
    { role: 'user', message_id: 'request', conversation_id: 'conversation',
      content: 'Lên lịch Đà Lạt giúp mình.', created_at: '2026-12-18T12:00:00Z' },
    { role: 'assistant', message_id: 'plan', conversation_id: 'conversation',
      content, created_at: '2026-12-18T12:00:01Z' },
  ])
  client.setQueryData(['chat', 'checkpoint', 'test-user', 'conversation'], {
    revision: 1, workflow_id: 'workflow', episode_id: 'episode', transitions: 10, questions: [],
  })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/chats?conversation_id=conversation']}>
        <ChatsHome />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  expect(screen.getByRole('heading', { name: 'Lịch trình chuyến đi' })).toBeTruthy()
  expect(screen.getByRole('table').textContent).toContain('07:00–11:00')
  expect(screen.getByRole('cell', { name: 'Núi Lang Biang Tham quan' })).toBeTruthy()
  expect(screen.getByRole('columnheader', { name: 'Chi phí dự kiến' })).toBeTruthy()
  expect(screen.getByRole('row', { name: /Núi Lang Biang/ }).textContent).toContain('180.000–240.000 VND')
  expect(screen.getByRole('row', { name: /Gia Khanh Hotel/ }).textContent).toContain('Chưa có giá')
  expect(screen.getByRole('region', { name: 'Ngày 2 · 21/12/2026' }).textContent)
    .toContain('Không có hoạt động được xếp lịch.')
  expect(screen.getByText('Mình đã ghi nhận yêu cầu đi Đà Lạt.')).toBeTruthy()
  expect(screen.getByRole('article', { name: 'Tin nhắn của bạn' }).textContent).toContain('Lên lịch Đà Lạt giúp mình.')
  expect(screen.getByText('2.000.000–2.500.000 VND')).toBeTruthy()
  expect(screen.getByText('Tình trạng phòng chưa được xác nhận.')).toBeTruthy()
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
