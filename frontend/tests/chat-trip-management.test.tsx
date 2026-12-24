import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ChatsOverlay } from '../src/features/chat/components/ChatsOverlay'
import { tripService } from '../src/features/trip/services/tripService'
import { useAuthStore } from '../src/features/auth/store/useAuthStore'
import type { Trip } from '../src/features/trip/types'

vi.mock('../src/features/trip/services/tripService', () => ({ tripService: { list: vi.fn(), update: vi.fn(), remove: vi.fn() } }))
vi.mock('../src/features/chat/services/useConversations', () => ({
  conversationKeys: (userId: string) => ['chat', 'conversations', userId],
  useConversations: () => ({ data: [{ conversation_id: 'chat', trip_id: 'trip', title: 'Linked chat' }] }),
}))

const trip: Trip = { id: 'trip', ownerId: 'user', name: 'Đà Lạt', destination: 'Đà Lạt', when: '', duration: '', budget: '', cover: '', travelers: [], chats: [] }
beforeEach(() => {
  useAuthStore.setState({ ready: true, user: { id: 'user', role: 'traveler', email: '', firstName: '', lastName: '' } })
  vi.mocked(tripService.list).mockResolvedValue([trip])
})
afterEach(() => { cleanup(); vi.resetAllMocks(); useAuthStore.setState({ user: null }) })

function mount() {
  const navigate = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/chats?conversation_id=chat']}>
    <ChatsOverlay onNavigate={navigate} />
  </MemoryRouter></QueryClientProvider>)
  return { navigate, client }
}

it('renames a trip from Chats and refreshes the linked conversation list', async () => {
  const { client } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Trip options for Đà Lạt' }))
  fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Trip name' }), { target: { value: '  Gia đình đi Đà Lạt  ' } })
  const renamed = { ...trip, name: 'Gia đình đi Đà Lạt' }
  vi.mocked(tripService.update).mockResolvedValue(renamed)
  vi.mocked(tripService.list).mockResolvedValue([renamed])
  const invalidation = vi.spyOn(client, 'invalidateQueries')
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(tripService.update).toHaveBeenCalledWith('trip', { name: 'Gia đình đi Đà Lạt' }))
  expect(await screen.findByRole('button', { name: 'Trip options for Gia đình đi Đà Lạt' })).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(invalidation).toHaveBeenCalledWith({ queryKey: ['chat', 'conversations', 'user'] })
})

it('waits for delete confirmation, keeps the trip on errors, and leaves a deleted trip chat', async () => {
  const { navigate } = mount()
  fireEvent.click(await screen.findByRole('button', { name: 'Trip options for Đà Lạt' }))
  fireEvent.click(screen.getByRole('button', { name: 'Delete', exact: true }))
  expect(tripService.remove).not.toHaveBeenCalled()
  expect(screen.getByText(/its itinerary and linked chats/)).toBeTruthy()
  vi.mocked(tripService.remove).mockRejectedValueOnce(new Error('A chat turn is still being processed'))
  fireEvent.click(screen.getByRole('button', { name: 'Delete trip', exact: true }))
  expect((await screen.findByRole('alert')).textContent).toContain('still being processed')
  expect(screen.getByRole('button', { name: 'Trip options for Đà Lạt' })).toBeTruthy()
  vi.mocked(tripService.remove).mockResolvedValue(undefined)
  vi.mocked(tripService.list).mockResolvedValue([])
  fireEvent.click(screen.getByRole('button', { name: 'Delete trip', exact: true }))
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('/chats'))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Trip options for Đà Lạt' })).toBeNull())
})
