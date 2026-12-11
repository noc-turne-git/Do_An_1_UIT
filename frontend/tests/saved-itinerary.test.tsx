import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import itinerary from '../../shared/samples/itinerary.json'
import places from '../../shared/samples/itinerary_places.json'
import { TripPage } from '../src/pages/TripPage'

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string }; ready: boolean }) => unknown) =>
    select({ user: { id: 'test-user' }, ready: true }),
}))
vi.mock('../src/lib/supabase', () => ({
  requireSupabase: () => ({
    auth: { getSession: async () => ({ data: { session: { user: { id: 'test-user' }, access_token: 'test-token' } } }) },
  }),
}))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows the same saved days, times and place names after a fresh page mount', async () => {
  const route = `/trips/${itinerary.trip_id}`
  const title = 'Đà Lạt — lịch trình mẫu 3 ngày'
  const placeNames: Record<string, string> = Object.fromEntries(
    Object.entries(places).map(([id, place]) => [id, place.name]),
  )
  const fetch = vi.fn(async (url: string) => Response.json(
    url.endsWith('/itinerary') ? { itinerary, place_names: placeNames } : { title },
  ))
  vi.stubGlobal('fetch', fetch)

  for (let attempt = 0; attempt < 2; attempt++) {
    const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } })
    const view = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>
          <Routes><Route path="/trips/:tripId" element={<TripPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await screen.findByRole('heading', { name: title })
    expect(screen.getByText(itinerary.summary.summary_message)).toBeTruthy()
    const headings = screen.getAllByRole('heading', { level: 3 })
    expect(headings).toHaveLength(itinerary.days.length)
    itinerary.days.forEach((day, index) => {
      expect(headings[index].textContent).toContain(day.date)
      const rows = within(headings[index].parentElement!).getAllByRole('listitem')
      expect(rows).toHaveLength(day.activities.length)
      day.activities.forEach((activity, activityIndex) => {
        const row = rows[activityIndex]
        expect(row.textContent).toContain(placeNames[activity.place_id])
        expect(row.textContent).toContain(`${activity.start_time}–${activity.departure_time}`)
        if (activity.arrival_time !== activity.start_time) {
          expect(row.textContent).toContain(`Arrival ${activity.arrival_time}`)
        }
        if (activity.travel_minutes_from_previous === null) {
          expect(row.textContent).not.toContain('min travel')
        }
      })
    })
    view.unmount()
    client.clear()
  }
  const itineraryCalls = fetch.mock.calls.filter(([url]) => url.endsWith(`/api/v1${route}/itinerary`))
  expect(itineraryCalls).toHaveLength(2)
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching(`/api/v1${route}/itinerary$`),
    expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer test-token' }) }))
})
