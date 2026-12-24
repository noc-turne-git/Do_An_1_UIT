import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { TripPage } from '../src/pages/TripPage'
import type { SavedItinerary } from '../src/features/itinerary/services/itineraryService'
import type { Workspace, WorkspaceChanges } from '../src/features/itinerary/services/workspaceService'

vi.mock('../src/features/auth/store/useAuthStore', () => {
  const state = { user: { id: 'owner' }, ready: true }
  return { useAuthStore: Object.assign((select: (value: typeof state) => unknown) => select(state), { getState: () => state }) }
})
vi.mock('../src/lib/supabase', () => ({
  requireSupabase: () => ({ auth: { getSession: async () => ({ data: { session: { user: { id: 'owner' }, access_token: 'token' } } }) } }),
}))

const tripId = '00000000-0000-4000-8000-000000000001'
const route = `/trips/${tripId}`
const saved: SavedItinerary = {
  place_names: { lake: 'Lake' },
  itinerary: {
    currency: 'VND', summary: { summary_message: 'Saved plan', price_status: 'UNKNOWN', total_cost: null },
    days: [{ day: 1, date: '2027-01-03', activities: [{
      place_id: 'lake', arrival_time: '09:00', start_time: '09:00', departure_time: '10:00',
      travel_minutes_from_previous: null, estimated_total_cost: null, price_status: 'UNKNOWN',
    }] }],
  },
  details: {
    destination: 'Đà Lạt', travelers: 2, budget_total_vnd: null, interests: ['Nature'],
    pace: 'relaxed', transport_modes: ['walking'], constraints: [], place_coordinates: {},
  },
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function setup(search = '') {
  let workspace: Workspace = {
    trip_id: tripId, revision: 3, has_activity_overrides: false, preferences: [],
    activities: [{ id: 'lake', day: 1, place_id: 'lake', name: 'Lake', start_time: '09:00', end_time: '10:00' }],
  }
  let saveStatus = 200
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/workspace')) {
      if (init?.method === 'PATCH') {
        if (saveStatus !== 200) return Response.json({ detail: 'Save failed' }, { status: saveStatus })
        const { expected_revision, ...changes } = JSON.parse(String(init.body)) as WorkspaceChanges & { expected_revision: number }
        expect(expected_revision).toBe(workspace.revision)
        workspace = { ...workspace, ...changes, revision: workspace.revision + 1,
          has_activity_overrides: workspace.has_activity_overrides || 'activities' in changes }
      }
      return Response.json(workspace)
    }
    if (url.includes('/itinerary?')) return Response.json(saved)
    if (url.endsWith(route)) return Response.json({ trip_id: tripId, user_id: 'owner', title: 'My trip' })
    return Response.json([])
  })
  vi.stubGlobal('fetch', fetch)
  const clients: QueryClient[] = []
  function Location() {
    const location = useLocation()
    return <output data-testid="location">{location.pathname + location.search}</output>
  }
  const mount = () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    clients.push(client)
    return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[route + search]}>
      <Routes><Route path="/trips/:tripId" element={<TripPage />} /></Routes><Location />
    </MemoryRouter></QueryClientProvider>)
  }
  const view = mount()
  return { view, mount, fetch, clients, workspace: () => workspace,
    failSave: (status: number) => { saveStatus = status } }
}

it.each(['', '?tab=Calendar', '?workspace=edit&tab=Calendar'])(
  'edits Calendar directly and cancels without changing the URL or saved data (%s)', async (search) => {
    const app = setup(search)
    await screen.findByRole('heading', { name: 'My trip' })
    if (!search) fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
    expect(screen.queryByText('Edit workspace')).toBeNull()
    expect(screen.getByRole('heading', { name: 'Calendar' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy()
    expect(app.view.container.querySelector('[data-calendar-event="lake"]')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Edit' })).toBeTruthy()
    expect(screen.getByText('09:00 – 10:00')).toBeTruthy()
    expect(screen.getByTestId('location').textContent).toBe(route + search)
    expect(app.fetch.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(0)
    app.view.unmount()
    app.clients.forEach((client) => client.clear())
  },
)

it('saves a Calendar draft, shares the change with Itinerary and keeps it after a fresh page mount', async () => {
  const app = setup('?tab=Calendar')
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  const card = app.view.container.querySelector<HTMLDivElement>('[data-calendar-event="lake"]')!
  const calendar = card.parentElement!.parentElement!.parentElement!
  calendar.setPointerCapture = vi.fn()
  calendar.hasPointerCapture = vi.fn().mockReturnValue(true)
  calendar.releasePointerCapture = vi.fn()
  vi.spyOn(calendar, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1082, 800))
  fireEvent.pointerDown(card.firstElementChild!, { pointerId: 1, button: 0, clientX: 100, clientY: 100 })
  fireEvent.pointerUp(calendar, { pointerId: 1, button: 0, clientX: 100, clientY: 140 })
  expect(app.workspace().revision).toBe(3)
  fireEvent.click(screen.getByRole('tab', { name: 'Itinerary' }))
  expect(screen.getByText('09:00')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
  expect(card.textContent).toContain('9:30 AM')
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await screen.findByRole('button', { name: 'Edit' })
  expect(app.workspace()).toMatchObject({ revision: 4, has_activity_overrides: true,
    activities: [{ start_time: '09:30', end_time: '10:30' }] })
  fireEvent.click(screen.getByRole('tab', { name: 'Itinerary' }))
  expect(await screen.findByText('09:30')).toBeTruthy()
  app.view.unmount()
  app.clients.forEach((client) => client.clear())
  const refreshed = app.mount()
  await waitFor(() => expect(refreshed.container.querySelector('[data-calendar-event="lake"]')?.textContent).toContain('9:30 AM'))
  expect(screen.getByRole('button', { name: 'Edit' })).toBeTruthy()
  refreshed.unmount()
  app.clients.forEach((client) => client.clear())
  expect(saved.itinerary.days[0].activities[0].start_time).toBe('09:00')
})

it('keeps a Calendar draft on conflict and reloads without saving over the existing schedule', async () => {
  const app = setup('?tab=Calendar')
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  app.failSave(409)
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect((await screen.findByRole('alert')).textContent).toContain('Your draft is kept')
  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
  expect(app.workspace().revision).toBe(3)
  fireEvent.click(screen.getByRole('button', { name: 'Discard draft & reload' }))
  await screen.findByRole('button', { name: 'Edit' })
  expect(app.workspace().has_activity_overrides).toBe(false)
  app.view.unmount()
  app.clients.forEach((client) => client.clear())
})

it('opens Itinerary editing inside its tab and saves through the existing activity menu', async () => {
  const app = setup()
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  fireEvent.click(screen.getByRole('button', { name: 'Actions for Lake' }))
  fireEvent.click(screen.getByRole('button', { name: 'Edit details' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Edit details' }))
  fireEvent.change(dialog.getByLabelText('Place name'), { target: { value: 'My lake visit' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(app.workspace().activities[0].name).toBe('My lake visit')
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
  expect(await screen.findByText('My lake visit')).toBeTruthy()
  expect(screen.getByTestId('location').textContent).toBe(route)
  app.view.unmount()
  app.clients.forEach((client) => client.clear())
})

it('edits trip preferences locally while preserving the saved preference details and schedule', async () => {
  const app = setup()
  await screen.findByRole('heading', { name: 'My trip' })
  fireEvent.click(screen.getByRole('tab', { name: 'Trip preferences' }))
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
  expect(screen.getByText('Nature')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Trip preference' }), { target: { value: 'Quiet rooms' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add trip preference' }))
  await screen.findByText('Quiet rooms')
  fireEvent.click(screen.getByRole('button', { name: 'Done' }))
  expect(screen.getByText('Quiet rooms')).toBeTruthy()
  expect(screen.getByText('Nature')).toBeTruthy()
  expect(app.workspace().has_activity_overrides).toBe(false)
  expect(app.workspace().activities[0].start_time).toBe('09:00')
  const patches = app.fetch.mock.calls.filter(([, init]) => init?.method === 'PATCH')
  expect(patches).toHaveLength(1)
  expect(JSON.parse(String(patches[0][1]?.body))).not.toHaveProperty('activities')
  app.view.unmount()
  app.clients.forEach((client) => client.clear())
})

it('keeps an explicitly emptied schedule after switching tabs and reloading', async () => {
  const app = setup()
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  fireEvent.click(screen.getByRole('button', { name: 'Actions for Lake' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
  await waitFor(() => expect(app.workspace().activities).toEqual([]))
  expect(app.workspace().has_activity_overrides).toBe(true)
  fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }))
  await screen.findByRole('button', { name: 'Previous calendar days' })
  expect(app.view.container.querySelector('[data-calendar-event]')).toBeNull()
  app.view.unmount()
  app.clients.forEach((client) => client.clear())
  const refreshed = app.mount()
  await screen.findByRole('button', { name: 'Itinerary actions' })
  expect(screen.queryByRole('heading', { name: 'Lake' })).toBeNull()
  refreshed.unmount()
  app.clients.forEach((client) => client.clear())
})
