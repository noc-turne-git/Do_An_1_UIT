import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import itinerary from '../../shared/samples/itinerary.json'
import places from '../../shared/samples/itinerary_places.json'
import { TripPage } from '../src/pages/TripPage'
import { SavedMap } from '../src/features/trip/components/SavedTripTabs'
import { TripWorkspace } from '../src/features/trip/components/TripWorkspace'
import { getTripWorkspaceView } from '../src/features/trip/services/savedTripView'
import type { SavedItinerary } from '../src/features/itinerary/services/itineraryService'
import { ChatBudgetChart } from '../src/features/chat/components/ChatRichCards'

vi.mock('../src/features/auth/store/useAuthStore', () => {
  const state = { user: { id: 'test-user' }, ready: true }
  return { useAuthStore: Object.assign((select: (value: typeof state) => unknown) => select(state), { getState: () => state }) }
})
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

it('shows lodging separately and uses flexible amounts in the chat chart', () => {
  render(<ChatBudgetChart itinerary={{
    currency: 'VND', accommodation_nights: 2, accommodation_total: { min: 676_000, max: 676_000 },
    days: [{ day: 1, price_status: 'ESTIMATED', day_total_cost: { min: 806_000, max: 906_000 },
      flexible_cost: { min: 130_000, max: 230_000 } }],
  }} />)
  const chart = screen.getByRole('region', { name: 'Chi phí theo ngày' })
  expect(within(chart).getByText('Lưu trú · 2 đêm')).toBeTruthy()
  expect(within(chart).getByText('676.000 ₫')).toBeTruthy()
  expect(within(chart).getByText('130.000–230.000 ₫')).toBeTruthy()
  expect(within(chart).queryByText('806.000–906.000 ₫')).toBeNull()
})

it('shows original daily totals for a legacy receipt with only aggregates', () => {
  render(<ChatBudgetChart itinerary={{ currency: 'VND',
    days: [{ day: 1, price_status: 'ESTIMATED', day_total_cost: { min: 806_000, max: 906_000 } }],
  }} />)
  expect(screen.getByText('806.000–906.000 ₫')).toBeTruthy()
  expect(screen.queryByText(/Lưu trú/)).toBeNull()
})

it('focuses a saved stop again after the embedded map has been moved', () => {
  const saved: SavedItinerary = {
    place_names: { lake: 'Lake', park: 'Park', museum: 'Museum' },
    itinerary: {
      currency: 'VND',
      summary: { summary_message: '', price_status: 'UNKNOWN', total_cost: null },
      days: [{ day: 1, date: '2026-12-19', activities: ['lake', 'park', 'museum'].map((place_id) => ({
        place_id, arrival_time: '10:00', start_time: '10:00', departure_time: '11:00',
        travel_minutes_from_previous: null, estimated_total_cost: null, price_status: 'UNKNOWN',
      })) }],
    },
    details: {
      destination: null, travelers: null, budget_total_vnd: null, interests: [], pace: null,
      transport_modes: [], constraints: [], place_coordinates: { lake: [11.94, 108.46], park: [11.95, 108.43] },
    },
  }
  render(<SavedMap {...saved} />)
  const scrollIntoView = vi.fn()
  screen.getByTitle('Map of Lake').parentElement!.scrollIntoView = scrollIntoView
  const focus = screen.getByRole('button', { name: 'Focus on Park on map' })
  fireEvent.click(focus)
  const firstMap = screen.getByTitle('Map of Park') as HTMLIFrameElement
  expect(new URL(firstMap.src).searchParams.get('marker')).toBe('11.95,108.43')
  fireEvent.click(focus)
  expect(screen.getByTitle('Map of Park')).not.toBe(firstMap)
  expect(scrollIntoView).toHaveBeenCalledTimes(2)
  expect((screen.getByRole('button', { name: 'Focus on Museum on map' }) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.getAllByRole('link', { name: 'Open map' })).toHaveLength(3)
})

it('shows the same saved days, times and place names after a fresh page mount', async () => {
  const route = `/trips/${itinerary.trip_id}`
  const title = 'Đà Lạt — lịch trình mẫu 3 ngày'
  const placeNames: Record<string, string> = Object.fromEntries(
    Object.entries(places).map(([id, place]) => [id, place.name]),
  )
  const fetch = vi.fn(async (url: string) => Response.json(
    url.includes('/itinerary?include_details=true') ? { itinerary, place_names: placeNames }
      : url.endsWith('/workspace') ? { trip_id: itinerary.trip_id, revision: 0, activities: [], has_activity_overrides: false }
      : url.endsWith('/chat/conversations') || url.includes('/saved-places?') ? [] : { title },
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
    expect(await screen.findByText(/save places from explore/i)).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
    expect(screen.getByText(itinerary.days[0].date)).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Edit workspace' })).toBeNull()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false)
    view.unmount()
    client.clear()
  }
  const itineraryCalls = fetch.mock.calls.filter(([url]) => url.endsWith(`/api/v1${route}/itinerary?include_details=true`))
  expect(itineraryCalls).toHaveLength(2)
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining(`/api/v1${route}/itinerary?include_details=true`),
    expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer test-token' }) }))
})

it('reloads an undated itinerary and shows chưa cung cấp without losing activities', async () => {
  const route = `/trips/${itinerary.trip_id}`
  const undated = { ...itinerary, days: itinerary.days.map((day) => ({ ...day, date: null })) }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(
    url.includes('/itinerary?include_details=true') ? { itinerary: undated, place_names: { p001: 'Hồ Xuân Hương' } }
      : url.endsWith('/workspace') ? { trip_id: itinerary.trip_id, revision: 0, activities: [], has_activity_overrides: false }
      : url.endsWith('/chat/conversations') || url.includes('/saved-places?') ? [] : { title: 'Lịch chưa có ngày' },
  )))

  for (let attempt = 0; attempt < 2; attempt++) {
    const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0, retry: false } } })
    const view = render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>
          <Routes><Route path="/trips/:tripId" element={<TripPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await screen.findByRole('heading', { name: 'Lịch chưa có ngày' })
    const days = screen.getAllByRole('heading', { level: 3 })
    expect(days).toHaveLength(undated.days.length)
    days.forEach((heading, index) => {
      const day = heading.closest('section')!
      expect(within(day).getByText('chưa cung cấp')).toBeTruthy()
      expect(within(day).getAllByRole('listitem')).toHaveLength(undated.days[index].activities.length)
      expect(day.querySelector('time[datetime]')).toBeNull()
    })
    fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
    const calendarDays = screen.getAllByText(/^Day \d+$/)
    expect(calendarDays).toHaveLength(undated.days.length)
    calendarDays.forEach((day) => {
      expect(within(day.closest('header')!).getByText('chưa cung cấp')).toBeTruthy()
    })
    view.unmount()
    client.clear()
  }
})

it('limits the saved places and types in Ideas to the current trip destinations', async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open') }
  let savedPlaces = [
    { place_id: 'lake', name: 'Hồ Xuân Hương', area_id: 'da_lat', category: 'attraction' },
    { place_id: 'food', name: 'Bánh xèo Bà Dưỡng', area_id: 'da_nang', category: 'restaurant' },
    { place_id: 'museum', name: 'Bảo tàng Bình Định', area_id: 'quy_nhon', category: 'attraction' },
    { place_id: 'unassigned', name: 'Địa điểm chưa có khu vực', area_id: null },
  ]
  const fetch = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'DELETE') {
      savedPlaces = savedPlaces.filter((place) => place.place_id !== 'lake')
      return new Response(null, { status: 204 })
    }
    return Response.json(savedPlaces)
  })
  vi.stubGlobal('fetch', fetch)
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } })
  const workspace = (id: string, destination: string) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TripWorkspace trip={{ ...getTripWorkspaceView(id, 'Saved trip', null), destination }} />
      </MemoryRouter>
    </QueryClientProvider>
  )
  const view = render(workspace('dalat', 'Đà Lạt, Lâm Đồng'))
  fireEvent.click(screen.getByRole('tab', { name: 'Ideas' }))
  expect(await screen.findByRole('heading', { name: 'Hồ Xuân Hương' })).toBeTruthy()
  expect(screen.getByText('1 saved place in Đà Lạt')).toBeTruthy()
  expect(screen.queryByRole('option', { name: 'Restaurants' })).toBeNull()
  expect(screen.queryByRole('heading', { name: 'Bánh xèo Bà Dưỡng' })).toBeNull()

  const remove = screen.getByRole('button', { name: 'Remove from saved' })
  fireEvent.click(remove)
  const dialog = screen.getByRole('dialog', { name: 'Remove from saved places?' })
  expect(within(dialog).getByText('Hồ Xuân Hương')).toBeTruthy()
  fireEvent.click(within(dialog).getByRole('button', { name: 'Keep place' }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(fetch).not.toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ method: 'DELETE' }))
  expect(screen.getByText('1 saved place in Đà Lạt')).toBeTruthy()
  fireEvent.click(remove)
  fireEvent.click(within(dialog).getByRole('button', { name: 'Remove place' }))
  expect(await screen.findByText('0 saved place in Đà Lạt')).toBeTruthy()
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/saved-places/lake'), expect.objectContaining({ method: 'DELETE' }))

  view.rerender(workspace('multi-city', 'Quy Nhơn · Da Nang'))
  expect(await screen.findByRole('heading', { name: 'Bánh xèo Bà Dưỡng' })).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Bảo tàng Bình Định' })).toBeTruthy()
  expect(screen.getByText('2 saved places in Quy Nhơn and Da Nang')).toBeTruthy()
  fireEvent.change(screen.getByRole('combobox', { name: 'Filter ideas by type' }), { target: { value: 'Restaurants' } })
  expect(screen.getByText('1 saved place in Quy Nhơn and Da Nang')).toBeTruthy()
  expect(screen.queryByRole('heading', { name: 'Bảo tàng Bình Định' })).toBeNull()

  view.rerender(workspace('hanoi', 'Hà Nội'))
  expect(await screen.findByText(/save places from explore/i)).toBeTruthy()
  expect(screen.getByText('0 saved place in Hà Nội')).toBeTruthy()

  view.rerender(workspace('unassigned', ''))
  expect(await screen.findByText(/save places from explore/i)).toBeTruthy()
  expect(screen.getByText('0 saved place')).toBeTruthy()
  view.unmount()
  client.clear()
})
