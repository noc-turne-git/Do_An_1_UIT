import { beforeEach, expect, it, vi } from 'vitest'
import { tripService } from '../src/features/trip/services/tripService'
const { getSession, workspaceRequest } = vi.hoisted(() => ({ getSession: vi.fn(), workspaceRequest: vi.fn() }))
vi.mock('../src/lib/supabase', () => ({ supabase: { auth: { getSession } } }))
vi.mock('../src/features/itinerary/services/workspaceService', () => ({ workspaceRequest }))
beforeEach(() => { vi.resetAllMocks() })
it('keeps a new account empty instead of adding shared sample trips', async () => {
  getSession.mockResolvedValue({ data: { session: { user: { id: 'new' } } } })
  workspaceRequest.mockResolvedValue([])
  expect(await tripService.list()).toEqual([])
})
it('does not expose sample or previous account trips to guests', async () => {
  getSession.mockResolvedValue({ data: { session: null } })
  expect(await tripService.list()).toEqual([])
  expect(workspaceRequest).not.toHaveBeenCalled()
})
it('shows only trips returned for the authenticated account', async () => {
  getSession.mockResolvedValue({ data: { session: {} } })
  workspaceRequest.mockResolvedValue([{ trip_id: 'own', title: 'My trip', destination: null,
    start_date: null, end_date: null, budget: null, currency: 'VND', travelers: [], cover_url: null }])
  const trips = await tripService.list()
  expect(trips.map((trip) => trip.id)).toEqual(['own'])
  expect(trips[0]).toMatchObject({ chats: [], travelers: [], destination: '', budget: '', when: '' })
})
