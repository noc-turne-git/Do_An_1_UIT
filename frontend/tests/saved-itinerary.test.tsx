import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import itinerary from '../../shared/samples/itinerary.json'
import places from '../../shared/samples/itinerary_places.json'
import { TripPage } from '../src/pages/TripPage'
import { usePlaceCollection } from '../src/features/place/store/usePlaceCollection'

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string }; ready: boolean }) => unknown) =>
    select({ user: { id: 'test-user' }, ready: true }),
}))
vi.mock('../src/lib/supabase', () => ({
  supabase: { auth: { getSession: async () => ({ data: { session: { user: { id: 'test-user' }, access_token: 'test-token' } } }) } },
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
    url.includes('/itinerary?include_details=true') ? { itinerary, place_names: placeNames }
      : url.endsWith('/chat/conversations') ? [] : { title },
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
      const daySection = headings[index].closest('section')!
      expect(daySection.textContent).toContain(day.date)
      const rows = within(daySection).getAllByRole('listitem')
      expect(rows).toHaveLength(day.activities.length)
      day.activities.forEach((activity, activityIndex) => {
        const row = rows[activityIndex]
        expect(row.textContent).toContain(placeNames[activity.place_id])
        expect(row.textContent?.replace(/\s/g, '')).toContain(`${activity.start_time}–${activity.departure_time}`)
        if (activity.arrival_time !== activity.start_time) {
          expect(row.textContent).toContain(`Arrival ${activity.arrival_time}`)
        }
        if (activity.travel_minutes_from_previous === null) {
          expect(row.textContent).not.toContain('min travel')
        }
      })
    })
    fireEvent.click(screen.getByRole('tab', { name: 'Ideas' }))
    expect(await screen.findByRole('heading', { name: 'Yersin Park' })).toBeTruthy()
    expect(screen.getByRole('heading', { name: 'Cho Cu Ton That Dam' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'Lam Vien Square' })).toBeNull()
    act(() => usePlaceCollection.getState().toggleSaved('yersin'))
    expect(screen.queryByRole('heading', { name: 'Yersin Park' })).toBeNull()
    act(() => usePlaceCollection.getState().toggleSaved('yersin'))
    fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
    expect(screen.getByText(itinerary.days[0].date)).toBeTruthy()
    view.unmount()
    client.clear()
  }
  const itineraryCalls = fetch.mock.calls.filter(([url]) => url.endsWith(`/api/v1${route}/itinerary?include_details=true`))
  expect(itineraryCalls).toHaveLength(2)
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining(`/api/v1${route}/itinerary?include_details=true`),
    expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer test-token' }) }))
})
