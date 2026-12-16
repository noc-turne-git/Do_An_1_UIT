import { createElement, type ReactNode } from 'react'
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { useAuthStore } from '../src/features/auth/store/useAuthStore'
import { useSavedPlaces } from '../src/features/place/hooks/usePlaces'
import { placeService } from '../src/features/place/services/placeService'

const session = vi.hoisted(() => vi.fn())
vi.mock('../src/lib/supabase', () => ({
  supabase: null, requireSupabase: () => ({ auth: { getSession: session } }),
}))
function login(id: string) {
  session.mockResolvedValue({ data: { session: { user: { id }, access_token: id } } })
  useAuthStore.setState({ user: { id, role: 'traveler', email: id + '@example.com', firstName: '', lastName: '' },
    preferences: { savedPlaceIds: ['legacy'] }, ready: true })
}
function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } })
  return renderHook(useSavedPlaces, {
    wrapper: ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children),
  }).result
}
afterEach(() => {
  cleanup()
  useAuthStore.setState({ user: null, preferences: {} })
  vi.unstubAllGlobals()
})

it('shows only the saved rows for the signed-in account, even with legacy preferences', async () => {
  login('demo')
  const fetch = vi.fn().mockResolvedValueOnce(Response.json([{ place_id: 'db', name: 'Chợ Đà Lạt' }]))
    .mockResolvedValueOnce(Response.json([]))
  vi.stubGlobal('fetch', fetch)
  const result = setup()
  await waitFor(() => expect(result.current.data?.[0].id).toBe('db'))
  act(() => login('new'))
  expect(result.current.data).toBeUndefined()
  await waitFor(() => expect(result.current.data).toEqual([]))
  act(() => useAuthStore.setState({ user: null }))
  act(() => result.current.setSaved('db', true))
  expect(result.current.data).toBeUndefined()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('saves and removes using authenticated API writes and refreshes after empty 204 responses', async () => {
  login('demo')
  const fetch = vi.fn().mockResolvedValueOnce(Response.json([]))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json([{ place_id: 'db', name: 'Chợ Đà Lạt' }]))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json([]))
  vi.stubGlobal('fetch', fetch)
  const result = setup()
  await waitFor(() => expect(result.current.data).toEqual([]))
  act(() => result.current.setSaved('db', true))
  await waitFor(() => expect(result.current.data?.[0].name).toBe('Chợ Đà Lạt'))
  act(() => result.current.setSaved('db', false))
  await waitFor(() => expect(result.current.data).toEqual([]))
  for (const method of ['PUT', 'DELETE']) {
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching('/api/v1/saved-places/db$'),
      expect.objectContaining({ method, headers: expect.objectContaining({ Authorization: 'Bearer demo' }) }))
  }
})

it('refuses a write if the Supabase session changed while the old account was displayed', async () => {
  login('new')
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  await expect(placeService.setSaved('demo', 'db', true)).rejects.toThrow()
  expect(fetch).not.toHaveBeenCalled()
})
