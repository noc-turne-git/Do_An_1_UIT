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
    }),
  ))
  await waitFor(() => expect(screen.queryByLabelText('Tuổi của từng trẻ')).toBeNull())
  client.clear()
})
