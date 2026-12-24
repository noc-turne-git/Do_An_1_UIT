import { afterEach, expect, it, vi } from 'vitest'
import { matchesTripStatus } from '../src/features/trip/services/tripStatus'
import { tripService } from '../src/features/trip/services/tripService'
import { chatApi } from '../src/features/chat/services/chatApi'

vi.mock('../src/lib/supabase', () => {
  const supabase = { auth: { getSession: async () => ({ data: { session: { access_token: 'token' } } }) } }
  return { supabase, requireSupabase: () => supabase }
})

afterEach(() => vi.unstubAllGlobals())

it('groups trips by their last local calendar day and leaves undated trips in All', () => {
  const today = new Date(2026, 11, 17, 0, 1)
  const ongoing = { startDate: '2026-12-15', endDate: '2026-12-17' }
  expect(matchesTripStatus(ongoing, 'upcoming', today)).toBe(true)
  expect(matchesTripStatus(ongoing, 'past', today)).toBe(false)
  expect(matchesTripStatus({ startDate: '2026-12-16' }, 'past', today)).toBe(true)
  expect(matchesTripStatus({ endDate: '2026-12-18' }, 'upcoming', today)).toBe(true)
  expect(matchesTripStatus({}, 'all', today)).toBe(true)
  expect(matchesTripStatus({}, 'past', today)).toBe(false)
  expect(matchesTripStatus({}, 'upcoming', today)).toBe(false)
})

it('patches only the cover and accepts an empty delete response', async () => {
  const cover = 'data:image/webp;base64,abc'
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ trip_id: 'trip', cover_url: cover }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetch)
  expect((await tripService.update('trip', { cover })).cover).toBe(cover)
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching('/trips/trip$'), expect.objectContaining({
    method: 'PATCH', body: JSON.stringify({ cover_url: cover }),
  }))
  await tripService.remove('trip')
  expect(fetch).toHaveBeenLastCalledWith(expect.stringMatching('/trips/trip$'), expect.objectContaining({
    method: 'DELETE', headers: expect.objectContaining({ Authorization: 'Bearer token' }),
  }))
})

it('creates a draft on first save and updates the same conversation afterwards', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ conversation_id: 'abc' }))
    .mockResolvedValueOnce(Response.json({ conversation_id: 'abc', trip_details: { travelers: 3 } }))
  vi.stubGlobal('fetch', fetch)
  const draft = await chatApi.saveDetails({ destination: 'Hue' })
  expect(fetch.mock.calls[0][1].body).toBe(JSON.stringify({ trip_details: { destination: 'Hue' } }))
  const saved = await chatApi.saveDetails({ travelers: 3 }, draft.conversation_id)
  expect(fetch.mock.calls[1][0]).toMatch('/conversations/abc/trip-details')
  expect(saved.trip_details.travelers).toBe(3)
})

it('renames only the trip title through the existing trip endpoint', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json({ trip_id: 'trip', title: 'Gia đình đi Huế' }))
  vi.stubGlobal('fetch', fetch)
  expect((await tripService.update('trip', { name: 'Gia đình đi Huế' })).name).toBe('Gia đình đi Huế')
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching('/trips/trip$'), expect.objectContaining({
    method: 'PATCH', body: JSON.stringify({ title: 'Gia đình đi Huế' }),
  }))
})
