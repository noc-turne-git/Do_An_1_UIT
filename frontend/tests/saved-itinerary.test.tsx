import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import itinerary from '../../shared/samples/itinerary.json'
import places from '../../shared/samples/itinerary_places.json'
import { TripPage } from '../src/pages/TripPage'
import { SharedTripPage } from '../src/pages/SharedTripPage'

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { user: { id: string }; ready: boolean }) => unknown) =>
    select({ user: { id: 'test-user' }, ready: true }),
}))
vi.mock('../src/lib/supabase', () => {
  const supabase = {
    auth: { getSession: async () => ({ data: { session: { user: { id: 'test-user' }, access_token: 'test-token' } } }) },
  }
  return { supabase, requireSupabase: () => supabase }
})

const dialogMethods = {
  showModal: Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'showModal'),
  close: Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'close'),
}

beforeEach(() => {
  for (const method of ['showModal', 'close'] as const) {
    if (!dialogMethods[method]) Object.defineProperty(HTMLDialogElement.prototype, method, {
      configurable: true,
      value(this: HTMLDialogElement) { this.open = method === 'showModal' },
    })
  }
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  for (const method of ['showModal', 'close'] as const) {
    if (!dialogMethods[method]) Reflect.deleteProperty(HTMLDialogElement.prototype, method)
  }
})

it('shows the same saved days, times and place names after a fresh page mount', async () => {
  const route = `/trips/${itinerary.trip_id}`
  const title = 'Đà Lạt — lịch trình mẫu 3 ngày'
  const placeNames: Record<string, string> = Object.fromEntries(
    Object.entries(places).map(([id, place]) => [id, place.name]),
  )
  const fetch = vi.fn(async (url: string) => Response.json(
    url.includes('/chat/conversations?') ? [] : url.endsWith('/itinerary') ? { itinerary, place_names: placeNames }
      : url.endsWith('/workspace') ? { trip_id: itinerary.trip_id, revision: 0, activities: itinerary.days.flatMap((day) => day.activities.map((item, index) => ({ id: `${day.day}-${index}`, day: day.day, place_id: item.place_id, name: placeNames[item.place_id], start_time: item.start_time, end_time: item.departure_time }))) }
      : { title },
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
      const rows = Array.from(headings[index].closest('section')!.querySelectorAll('article'))
      expect(rows).toHaveLength(day.activities.length)
      day.activities.forEach((activity, activityIndex) => {
        const row = rows[activityIndex]
        expect(row.textContent).toContain(placeNames[activity.place_id])
        expect(row.textContent).toContain(activity.start_time)
        expect(row.textContent).toContain(activity.departure_time)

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

it('opens a saved week at the first activity and keeps trip tabs tied to its workspace', async () => {
  const id = itinerary.trip_id
  const trip = { user_id: 'test-user', title: 'Đà Nẵng · 7 ngày', destination: 'Đà Nẵng, Việt Nam', start_date: '2027-04-04', end_date: '2027-04-10' }
  const workspace = {
    trip_id: id, revision: 1,
    activities: [{ id: 'first', day: 1, name: 'Cầu Rồng', start_time: '08:30', end_time: '10:30' },
      { id: 'last', day: 7, name: 'Chợ Cồn', start_time: '14:00', end_time: '16:00' }],
    ideas: [{ id: 'idea', name: 'Bãi biển Mỹ Khê' }],
    preferences: [{ id: 'pref', text: 'Visit museums', status: 'accepted' }],
  }
  const inviteToken = 'i'.repeat(43)
  const shareToken = 's'.repeat(43)
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/chat/conversations/chat/messages')) return Response.json([{ message_id: 'msg', role: 'user', content: 'My trip question' }])
    if (url.endsWith('/itinerary')) return Response.json({}, { status: 404 })
    if (url.endsWith('/chat/conversations?trip_id=' + id)) return Response.json([{ conversation_id: 'chat', title: 'My plans' }])
    if (url.includes('/invite-candidates?')) return Response.json([{ user_id: 'traveler-id', full_name: 'Linh', avatar_url: null }])
    if (url.endsWith('/members') && init?.method === 'POST') return new Response(null, { status: 204 })
    if (url.endsWith('/links')) return Response.json({ token: init?.body === '{"kind":"invite"}' ? inviteToken : shareToken })
    if (url.endsWith('/workspace') && init?.method === 'PATCH') {
      const { notes } = JSON.parse(String(init.body))
      return Response.json({ ...workspace, revision: 2, notes })
    }
    return Response.json(url.endsWith('/workspace') ? workspace : trip)
  })
  vi.stubGlobal('fetch', fetch)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/trips/' + id + '?tab=Calendar']}>
      <Routes><Route path="/trips/:tripId" element={<TripPage />} /></Routes>
    </MemoryRouter>
  </QueryClientProvider>)
  await screen.findByRole('heading', { name: trip.title })
  expect(screen.getAllByRole('tab')).toHaveLength(5)
  expect(screen.getByRole('separator')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'When: 7 days' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'When: 7 days' }))
  expect(screen.getByRole('button', { name: 'Flexible' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  fireEvent.click(screen.getByRole('button', { name: 'Budget: Not set' }))
  expect(screen.getByRole('radiogroup', { name: 'Budget range' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  expect(within(screen.getByRole('heading', { name: 'Calendar' }).parentElement!).getByText('7 days')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Invite' }))
  let modal = within(screen.getByRole('dialog', { name: 'Invite travelers' }))
  expect(modal.queryByRole('button', { name: 'Create invite link' })).toBeNull()
  const invite = modal.getByRole<HTMLInputElement>('textbox', { name: 'Invitation link' })
  expect(modal.getByRole('button', { name: 'Copy link' })).toBeTruthy()
  await waitFor(() => expect(invite.value).toBe(window.location.origin + '/trips/' + id + '#invite=' + inviteToken))
  fireEvent.click(await modal.findByRole('button', { name: 'Invite Linh' }))
  expect(await modal.findByText('Linh was invited and can now edit this trip.')).toBeTruthy()
  fireEvent.click(modal.getByRole('button', { name: 'Close' }))

  fireEvent.click(screen.getByRole('button', { name: 'Share', exact: true }))
  modal = within(screen.getByRole('dialog', { name: 'Share trip' }))
  expect(modal.queryByRole('button', { name: 'Create share link' })).toBeNull()
  expect(modal.queryByRole('button', { name: 'Download JSON' })).toBeNull()
  const share = modal.getByRole<HTMLInputElement>('textbox', { name: 'Share link' })
  expect(modal.getByRole('button', { name: 'Copy link' })).toBeTruthy()
  await waitFor(() => expect(share.value).toBe(window.location.origin + '/shared-trips/' + shareToken))
  expect(modal.getByRole('link', { name: 'Facebook' }).getAttribute('href')).toContain(encodeURIComponent(share.value))
  fireEvent.click(modal.getByRole('button', { name: 'Close' }))

  const addNote = screen.getByRole('button', { name: 'Add note' })
  fireEvent.click(addNote)
  const composer = within(addNote.parentElement!)
  fireEvent.change(composer.getByRole('textbox', { name: 'Trip note' }), { target: { value: 'Bring a raincoat' } })
  fireEvent.click(composer.getByRole('button', { name: 'Save note' }))
  expect(await screen.findByText('Bring a raincoat')).toBeTruthy()
  expect(addNote.getAttribute('aria-expanded')).toBe('false')
  expect(screen.getByText(/Sun,? 4 Apr/)).toBeTruthy()
  expect(screen.getByText('Cầu Rồng')).toBeTruthy()
  const grid = screen.getByRole('heading', { name: 'Calendar' }).closest('section')?.querySelector('.overflow-auto')
  expect(grid?.classList.contains('max-h-[65vh]')).toBe(true)
  expect(grid?.scrollTop).toBeGreaterThan(0)
  fireEvent.click(screen.getByRole('button', { name: 'Next calendar days' }))
  expect(screen.getByText('Day 7')).toBeTruthy()
  expect(screen.getByText(/Sat,? 10 Apr/)).toBeTruthy()
  expect(screen.getByText('Chợ Cồn')).toBeTruthy()
  expect(screen.queryByText('Day 8')).toBeNull()
  fireEvent.click(screen.getByRole('tab', { name: 'Ideas' }))
  expect(screen.getByText('Bãi biển Mỹ Khê')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /＋ Add/ }))
  expect(screen.getByText('Upload photo')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  fireEvent.click(screen.getByRole('tab', { name: 'Trip preferences' }))
  expect(screen.getByText('Visit museums')).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: 'My plans' }))
  expect(await screen.findByText('My trip question')).toBeTruthy()
  expect(screen.getByRole('tab', { name: 'Trip preferences' }).getAttribute('aria-selected')).toBe('true')
})

it('opens a view-only link with a public itinerary request', async () => {
  const token = 's'.repeat(43)
  const fetch = vi.fn(async () => Response.json({
    title: 'Shared trip', destination: 'Đà Nẵng',
    activities: [{ name: 'Cầu Rồng', day: 1, start_time: '08:30:00', end_time: '10:30:00' }],
  }))
  vi.stubGlobal('fetch', fetch)
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/shared-trips/' + token]}>
      <Routes><Route path="/shared-trips/:token" element={<SharedTripPage/>}/></Routes>
    </MemoryRouter>
  </QueryClientProvider>)
  expect(await screen.findByRole('heading', { name: 'Shared trip' })).toBeTruthy()
  expect(screen.getByText('Cầu Rồng')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull()
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching('/api/v1/shared-trips/view$'),
    expect.objectContaining({ method: 'POST', body: JSON.stringify({ token }), headers: { 'Content-Type': 'application/json' } }))
})
