import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { TripList } from '../src/features/trip/components/TripList'

vi.mock('../src/lib/supabase', () => {
  const supabase = { auth: { getSession: async () => ({
    data: { session: { access_token: 'token', user: { id: 'owner' } } },
  }) } }
  return { supabase, requireSupabase: () => supabase }
})
vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string }; ready: boolean }) => unknown) =>
    select({ user: { id: 'owner' }, ready: true }),
}))
vi.mock('../src/features/trip/components/NewTripModal', () => ({ NewTripModal: () => null }))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('renames a saved trip from its card and keeps the name after reloading the list', async () => {
  let trip = { trip_id: 'trip', user_id: 'owner', title: 'Weekend', destination: 'Da Lat' }
  const patch = vi.fn()
    .mockReturnValueOnce(new Response(null, { status: 500 }))
    .mockImplementationOnce(({ title }: { title: string }) => {
      trip = { ...trip, title }
      return Response.json(trip)
    })
  vi.stubGlobal('fetch', vi.fn((url: string, request: RequestInit) => {
    if (request.method === 'PATCH' && url.endsWith('/trips/trip')) {
      return patch(JSON.parse(String(request.body)))
    }
    return Response.json([trip])
  }))

  const openList = () => render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter><TripList /></MemoryRouter>
    </QueryClientProvider>,
  )
  const page = openList()
  await screen.findByRole('link', { name: 'Open Weekend' })
  fireEvent.click(screen.getByRole('button', { name: 'Trip options' }))
  fireEvent.click(screen.getByRole('button', { name: 'Rename trip' }))

  const input = screen.getByRole<HTMLInputElement>('textbox', { name: 'Trip name' })
  const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
  expect(input.value).toBe('Weekend')
  fireEvent.change(input, { target: { value: '   ' } })
  expect(save.disabled).toBe(true)
  fireEvent.change(input, { target: { value: '  Da Lat with friends  ' } })
  fireEvent.click(save)
  expect((await screen.findByRole('alert')).textContent).toContain('Could not rename this trip.')
  expect(input.value).toBe('  Da Lat with friends  ')

  fireEvent.click(save)
  await screen.findByRole('link', { name: 'Open Da Lat with friends' })
  expect(patch.mock.calls).toEqual([[{ title: 'Da Lat with friends' }], [{ title: 'Da Lat with friends' }]])
  expect(screen.queryByRole('dialog')).toBeNull()
  page.unmount()
  openList()
  await screen.findByRole('link', { name: 'Open Da Lat with friends' })
})
