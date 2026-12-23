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


it('preserves saved trip metadata for the signed-in account', async () => {
  getSession.mockResolvedValue({ data: { session: { user: { id: 'owner' } } } })
  workspaceRequest.mockResolvedValue([{ trip_id: 'saved', user_id: 'owner', title: 'Saved trip',
    destination: 'Hội An', start_date: '2026-12-01', end_date: '2026-12-03',
    budget: 500, currency: 'USD', travelers: ['Sam'], cover_url: 'https://example.org/trip.jpg' }])
  expect(await tripService.list('another-account')).toEqual([])
  expect(workspaceRequest).not.toHaveBeenCalled()
  expect(await tripService.list('owner')).toMatchObject([{ id: 'saved', ownerId: 'owner',
    destination: 'Hội An', startDate: '2026-12-01', endDate: '2026-12-03', budget: '500 USD',
    travelers: ['Sam'], cover: 'https://example.org/trip.jpg' }])
  expect(workspaceRequest.mock.calls[0][0]).toContain('saved_only=true')
})

it('creates a read-only link for the public trip page', async () => {
  workspaceRequest.mockResolvedValue({ token: 'view-token' })
  expect(await tripService.viewLink('trip')).toBe(window.location.origin + '/shared-trips/view-token')
  expect(workspaceRequest).toHaveBeenCalledWith('/trips/trip/links', {
    method: 'POST', body: JSON.stringify({ kind: 'view' }),
  })
})

it('requests only saved itineraries from the shared trip service', async () => {
  getSession.mockResolvedValue({ data: { session: { user: { id: 'owner' } } } })
  workspaceRequest.mockResolvedValue([{
    trip_id: 'saved-trip', user_id: 'owner', title: 'Đà Lạt', start_date: '2027-01-03', end_date: '2027-01-04',
    destination: 'Đà Lạt', budget: null, currency: 'VND', travelers: [], cover_url: null,
    suggested_cover_url: 'https://example.org/stop.jpg',
  }])
  const signal = new AbortController().signal
  expect(await tripService.list('owner', signal)).toMatchObject([
    { id: 'saved-trip', name: 'Đà Lạt', startDate: '2027-01-03', endDate: '2027-01-04',
      cover: '', suggestedCover: 'https://example.org/stop.jpg' },
  ])
  expect(workspaceRequest).toHaveBeenCalledWith('/trips?saved_only=true&limit=100&offset=0', { signal })
})
