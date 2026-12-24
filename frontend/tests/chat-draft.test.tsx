import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, renderHook, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { useChatTurn } from '../src/features/chat/services/useChatTurn'
import { ChatsHome } from '../src/features/chat/components/ChatsHome'
import { chatApi, type ChatMessage, type ChatTurn } from '../src/features/chat/services/chatApi'
import { workspaceRequest } from '../src/features/itinerary/services/workspaceService'
import { TripDetailRedesign } from '../src/features/trip/components/TripDetailRedesign'
import { useAuthStore } from '../src/features/auth/store/useAuthStore'

vi.mock('../src/features/chat/services/chatApi', () => ({
  chatApi: { send: vi.fn(), history: vi.fn(), conversation: vi.fn(), list: vi.fn(), checkpoint: vi.fn() },
}))
vi.mock('../src/features/itinerary/services/workspaceService', () => ({ workspaceRequest: vi.fn() }))
vi.mock('../src/features/trip/components/TripWorkspace', () => ({ EditableTripWorkspace: () => null, TripWorkspace: () => null }))

const conversation = { conversation_id: 'chat', trip_id: 'trip', title: 'Trip chat', updated_at: '' }
const trip = {
  trip_id: 'trip', user_id: 'user', title: 'Trip', destination: null, start_date: null,
  end_date: null, cover_url: null, currency: 'VND', budget: null, travelers: [], saved: null,
}
const userMessage: ChatMessage = {
  message_id: 'user-message', conversation_id: 'chat', role: 'user', content: 'First message', created_at: '',
}
const reply: ChatTurn = {
  ...userMessage,
  assistant: { ...userMessage, message_id: 'reply', role: 'assistant', content: 'Agent reply' },
  trip_summary: null, parser_status: 'clarifying', missing_fields: [], error_code: null, input_id: 'input',
  revision: 1, workflow_id: null, episode_id: null, workflow_status: null, questions: [],
  clarification_round: 0, destination_round: 0, remaining_destination_rounds: 0, selection_policy: null, transitions: null,
}

HTMLElement.prototype.scrollIntoView = vi.fn()

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.resetAllMocks()
  useAuthStore.setState({ user: null })
})

it.each(['main', 'trip', 'new trip'] as const)('allows a new draft while %s chat is sending', async (view) => {
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(reply)
  vi.mocked(chatApi.conversation).mockResolvedValue({ ...conversation, trip_details: {} })
  vi.mocked(workspaceRequest).mockImplementation(async (_path, init) =>
    init?.method === 'POST' ? conversation : [conversation],
  )
  let finish!: (result: ChatTurn) => void
  vi.mocked(chatApi.send).mockReturnValue(new Promise((resolve) => { finish = resolve }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const screen = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[{
        main: '/chats?conversation_id=chat', trip: '/trips/trip?chatId=chat', 'new trip': '/trips/trip',
      }[view]]}>
        {view === 'main' ? <ChatsHome /> : (
          <TripDetailRedesign trip={trip} tripId="trip" userId="user" workspace={{ trip_id: 'trip', revision: 0, activities: [] }} />
        )}
      </MemoryRouter>
    </QueryClientProvider>,
  )
  const input = () => screen.getByRole<HTMLInputElement | HTMLTextAreaElement>('textbox')
  const send = () => screen.getByRole<HTMLButtonElement>('button', { name: /^Send( message)?$/ })
  fireEvent.change(input(), { target: { value: 'First message' } })
  await waitFor(() => expect(send().disabled).toBe(false))
  fireEvent.click(send())
  expect(await screen.findByText('First message')).toBeTruthy()
  expect(input().disabled).toBe(false)
  fireEvent.change(input(), { target: { value: 'Follow-up message' } })
  expect(send().disabled).toBe(true)
  expect(chatApi.send).toHaveBeenCalledOnce()

  vi.mocked(chatApi.history).mockResolvedValue([userMessage, reply.assistant])
  finish(reply)
  expect(await screen.findByText('Agent reply')).toBeTruthy()
  await waitFor(() => expect(send().disabled).toBe(false))
  expect(input().value).toBe('Follow-up message')
})

it.each(['main', 'trip'] as const)('restores the unsent draft after refreshing %s chat', async (view) => {
  vi.mocked(chatApi.history).mockResolvedValue([])
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(reply)
  vi.mocked(chatApi.conversation).mockResolvedValue({ ...conversation, trip_details: {} })
  vi.mocked(workspaceRequest).mockResolvedValue([conversation])
  const mount = () => render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[view === 'main' ? '/chats?conversation_id=chat' : '/trips/trip?chatId=chat']}>
        {view === 'main' ? <ChatsHome /> : <TripDetailRedesign trip={trip} tripId="trip" userId="user"
          workspace={{ trip_id: 'trip', revision: 0, activities: [] }} />}
      </MemoryRouter>
    </QueryClientProvider>,
  )
  const first = mount()
  fireEvent.change(await first.findByRole('textbox'), { target: { value: 'Tôi đang nhập, chưa gửi' } })
  first.unmount()
  const refreshed = mount()
  await waitFor(() => expect((refreshed.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Tôi đang nhập, chưa gửi'))
  expect(chatApi.send).not.toHaveBeenCalled()
})

it('restores grouped question references, retries one receipt, and advances after success', async () => {
  const refs = { expected_revision: 4, expected_input_revision: 0, expected_transitions: 7, workflow_id: 'w', episode_id: 'e', question_id: 'q' }
  vi.mocked(chatApi.conversation).mockResolvedValue({ ...conversation, trip_details: {}, turn_context: refs })
  const sent = vi.mocked(chatApi.send)
    .mockRejectedValueOnce(new Error('timeout'))
    .mockResolvedValue({ ...reply, revision: 5, input_revision: 2, transitions: 8, workflow_id: 'w', episode_id: 'e' })
  const client = new QueryClient()
  const { result } = renderHook(() => useChatTurn('user', 'chat'), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  })
  await waitFor(() => expect(result.current.conversation.isSuccess).toBe(true))
  await expect(result.current.send('3. 0', 'chat')).rejects.toThrow('timeout')
  await result.current.send('3. 0', 'chat')
  const original = sent.mock.calls[0][2]
  expect(original).toEqual({ ...refs, input_id: expect.any(String) })
  expect(sent.mock.calls[1][2]).toEqual(original)
  await result.current.send('3. 0', 'chat')
  expect(sent.mock.calls[2][2]).toMatchObject({ expected_revision: 5, expected_input_revision: 2, expected_transitions: 8 })
  expect(sent.mock.calls[2][2]?.question_id).toBeUndefined()
  expect(sent.mock.calls[2][2]?.input_id).not.toBe(original?.input_id)
})

it.each(['main', 'trip'] as const)('sends the favorite card binding and refreshes Saved Places in %s chat', async (surface) => {
  useAuthStore.setState({ user: { id: 'user', role: 'traveler', email: 'user@example.test', firstName: '', lastName: '' } })
  const card = { confirmation_id: 'issued-by-server', action: 'add', status: 'pending', revision: 1,
    place_name: 'Cafe', current_note: null, proposed_note: 'Ghé sáng',
    expires_at: new Date(Date.now() + 60000).toISOString() } as const
  vi.mocked(chatApi.history).mockResolvedValue([{ ...reply.assistant, favorite_card: card }])
  vi.mocked(chatApi.list).mockResolvedValue([])
  vi.mocked(chatApi.checkpoint).mockResolvedValue(reply)
  vi.mocked(chatApi.conversation).mockResolvedValue({ ...conversation, trip_details: {} })
  vi.mocked(workspaceRequest).mockResolvedValue([conversation])
  vi.mocked(chatApi.send).mockResolvedValue({ ...reply, saved_places_changed: true, revision: 2 })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const screen = render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[surface === 'main' ? '/chats?conversation_id=chat' : '/trips/trip?chatId=chat']}>
      {surface === 'main' ? <ChatsHome /> : <TripDetailRedesign trip={trip} tripId="trip" userId="user"
        workspace={{ trip_id: 'trip', revision: 0, activities: [] }} />}
    </MemoryRouter>
  </QueryClientProvider>)
  const button = await screen.findByRole('button', { name: 'Lưu' })
  await waitFor(() => expect(screen.queryByText('Loading chat…')).toBeNull())
  fireEvent.click(button)
  await waitFor(() => expect(chatApi.send).toHaveBeenCalledOnce())
  expect(vi.mocked(chatApi.send).mock.calls[0][2]).toEqual({
    input_id: expect.any(String), expected_revision: 1,
    favorite_answer: { confirmation_id: 'issued-by-server', decision: 'confirm' },
  })
  await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['places', 'saved', 'user'] }))
})

it('guards favorite cache invalidation when the account changes before commit is acknowledged', async () => {
  const user = { id: 'user', role: 'traveler' as const, email: '', firstName: '', lastName: '' }
  useAuthStore.setState({ user })
  vi.mocked(chatApi.conversation).mockResolvedValue({ ...conversation, trip_details: {} })
  let acknowledge!: (value: ChatTurn) => void
  vi.mocked(chatApi.send).mockReturnValue(new Promise((resolve) => { acknowledge = resolve }))
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const { result } = renderHook(() => useChatTurn('user', 'chat'), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  })
  const sending = result.current.send('Lưu', 'chat', { confirmation_id: 'issued-by-server', decision: 'confirm' }, 1)
  expect(invalidate).not.toHaveBeenCalled()
  useAuthStore.setState({ user: { ...user, id: 'new-account' } })
  acknowledge({ ...reply, saved_places_changed: true, revision: 2 })
  await sending
  expect(invalidate).not.toHaveBeenCalled()
})
