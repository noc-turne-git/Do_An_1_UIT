import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatsHome } from '../src/features/chat/components/ChatsHome'
import { chatApi, type ChatCheckpoint } from '../src/features/chat/services/chatApi'

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string; firstName: string; lastName: string } }) => unknown) =>
    select({ user: { id: 'test-user', firstName: 'An', lastName: '' } }),
}))
vi.mock('../src/features/chat/services/chatApi', () => ({
  chatApi: { checkpoint: vi.fn(), history: vi.fn(), send: vi.fn() },
}))
vi.mock('../src/features/chat/services/chatService', () => ({
  chatService: { inspirations: async () => ({ trips: [] }) },
}))
vi.mock('../src/features/trip', () => ({ useTrips: () => ({ data: [] }) }))
vi.mock('../src/features/trip/hooks/useTrips', () => ({ useCreateTrip: () => ({ mutate: vi.fn() }) }))
vi.mock('../src/features/trip/components/NewTripModal', () => ({ NewTripModal: () => null }))
vi.mock('../src/features/trip/components/TripFieldModals', () => ({ TripFieldModals: () => null }))

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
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
