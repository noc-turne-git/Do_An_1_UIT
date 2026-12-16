import { afterEach, expect, it, vi } from 'vitest'
import { addTripIdea, loadWorkspace, saveActivities } from '../src/features/itinerary/services/workspaceService'

vi.mock('../src/lib/supabase', () => ({
  requireSupabase: () => ({ auth: { getSession: async () => ({ data: { session: { access_token: 'token' } } }) } }),
}))

afterEach(() => vi.unstubAllGlobals())

it('loads and patches the same authenticated workspace, replacing only activities with the expected revision', async () => {
  const result = { trip_id: 'trip', revision: 8, activities: [] }
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => result })
  vi.stubGlobal('fetch', fetch)
  expect(await loadWorkspace('trip')).toEqual(result)
  expect(await saveActivities('trip', 7, [])).toEqual(result)
  expect(fetch).toHaveBeenLastCalledWith(expect.stringMatching('/api/v1/trips/trip/workspace$'), expect.objectContaining({
    method: 'PATCH', headers: expect.objectContaining({ Authorization: 'Bearer token' }),
    body: JSON.stringify({ expected_revision: 7, activities: [] }),
  }))
})

it('preserves the conflict status for the editor to prevent overwrites', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 409, statusText: 'Conflict', json: async () => ({ detail: 'changed' }) }))
  await expect(saveActivities('trip', 7, [])).rejects.toMatchObject({ status: 409 })
})

it('adds a catalog place once and preserves the other ideas and workspace sections', async () => {
  const original = { id: 'note', name: 'Existing', favorite: true }
  const snapshot = { revision: 3, ideas: [original], notes: [{ text: 'Keep this' }] }
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(snapshot))
    .mockResolvedValueOnce(Response.json({ revision: 4 }))
  vi.stubGlobal('fetch', fetch)
  const place = { id: 'catalog-id', name: 'Lake' }
  await addTripIdea('trip', place)
  const patch = JSON.parse(fetch.mock.calls[1][1].body)
  expect(patch).toEqual({ expected_revision: 3, ideas: [
    original, { id: expect.any(String), place_id: place.id, name: place.name },
  ] })
  fetch.mockResolvedValueOnce(Response.json({ ...snapshot, ideas: patch.ideas }))
  await addTripIdea('trip', place)
  expect(fetch).toHaveBeenCalledTimes(3)
})
