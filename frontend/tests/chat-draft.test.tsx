import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatsHome } from '../src/features/chat/components/ChatsHome'
import { chatApi, type ChatMessage, type ChatTurn } from '../src/features/chat/services/chatApi'
import { workspaceRequest } from '../src/features/itinerary/services/workspaceService'
import { TripDetailRedesign } from '../src/features/trip/components/TripDetailRedesign'

vi.mock('../src/features/chat/services/chatApi', () => ({
  chatApi: { send: vi.fn(), history: vi.fn(), conversation: vi.fn() },
}))
vi.mock('../src/features/itinerary/services/workspaceService', () => ({ workspaceRequest: vi.fn() }))
vi.mock('../src/features/trip/components/TripWorkspace', () => ({ TripWorkspace: () => null }))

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

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

it.each(['main', 'trip', 'new trip'] as const)('allows a new draft while %s chat is sending', async (view) => {
  vi.mocked(chatApi.history).mockResolvedValue([])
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
