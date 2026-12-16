import { act, cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TripSchedule } from '../src/features/itinerary/components/TripSchedule'
import { loadWorkspace, saveActivities, workspaceRequest, type Workspace } from '../src/features/itinerary/services/workspaceService'

vi.mock('../src/features/auth/store/useAuthStore', () => ({ useAuthStore: (select: (state: unknown) => unknown) => select({ user: { id: 'user-1' } }) }))
vi.mock('../src/features/itinerary/services/workspaceService', () => ({ loadWorkspace: vi.fn(), saveActivities: vi.fn(), workspaceRequest: vi.fn() }))

const tripId = '00000000-0000-4000-8000-000000000001'
const original: Workspace = { trip_id: tripId, revision: 4, activities: [
  { id: 'lake', day: 1, name: 'Lake', start_time: '09:00', end_time: '10:00', place_id: 'place-1', comments: [{ id: 'note', text: 'Meet here' }] },
  { id: 'all-day', day: 6, name: 'Explore', start_time: null, end_time: null },
] }

beforeEach(() => {
  vi.mocked(loadWorkspace).mockResolvedValue(structuredClone(original))
  vi.stubGlobal('requestAnimationFrame', vi.fn().mockReturnValue(1))
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
})
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals() })

async function setup(id = tripId) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const element = (tab: 'Calendar' | 'Itinerary') => <QueryClientProvider client={client}><MemoryRouter><TripSchedule tripId={id} title="Trip" tab={tab}/></MemoryRouter></QueryClientProvider>
  const view = render(element('Calendar'))
  await view.findByRole('button', { name: 'Edit' })
  const card = () => view.container.querySelector<HTMLDivElement>('[data-calendar-event]')!
  const drag = (dy: number) => {
    const target = card()
    const calendar = target.parentElement!.parentElement!.parentElement!
    calendar.setPointerCapture = vi.fn()
    calendar.hasPointerCapture = vi.fn().mockReturnValue(true)
    calendar.releasePointerCapture = vi.fn()
    vi.spyOn(calendar, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1082, 800))
    fireEvent.pointerDown(target.firstElementChild!, { pointerId: 1, button: 0, clientX: 100, clientY: 100 })
    fireEvent.pointerUp(calendar, { pointerId: 1, button: 0, clientX: 350, clientY: 100 + dy })
  }
  return { ...view, client, card, drag, switchTab: (tab: 'Calendar' | 'Itinerary') => view.rerender(element(tab)) }
}

it('requires Edit, saves the revision and full activity metadata, and shares the response with Itinerary after remount', async () => {
  const view = await setup()
  const before = view.card().style.top
  view.drag(40)
  expect(view.card().style.top).toBe(before)
  fireEvent.click(view.getByRole('button', { name: 'Edit' }))
  view.drag(40)
  expect(saveActivities).not.toHaveBeenCalled()
  const result = { ...original, revision: 5, activities: [{ ...original.activities[0], day: 2, start_time: '09:30', end_time: '10:30' }, original.activities[1]] }
  vi.mocked(saveActivities).mockResolvedValue(result)
  fireEvent.click(view.getByRole('button', { name: 'Save' }))
  await view.findByText('Saved. Itinerary is up to date.')
  expect(saveActivities).toHaveBeenCalledWith(tripId, 4, result.activities)
  view.switchTab('Itinerary')
  expect(view.getByText('09:30')).toBeTruthy()
  expect(view.getByText('Day 2')).toBeTruthy()
  expect(view.getByText('Explore')).toBeTruthy()
  view.switchTab('Calendar')
  fireEvent.click(view.getByRole('button', { name: 'Edit' }))
  view.drag(40)
  fireEvent.click(view.getByRole('button', { name: 'Cancel' }))
  expect(view.card().textContent).toContain('9:30 AM')
})

it('keeps a failed draft, blocks repeated saves on conflict and explicitly reloads', async () => {
  const view = await setup()
  fireEvent.click(view.getByRole('button', { name: 'Edit' }))
  view.drag(40)
  vi.mocked(saveActivities).mockRejectedValue({ status: 409 })
  fireEvent.click(view.getByRole('button', { name: 'Save' }))
  await view.findByRole('alert')
  expect(view.card().textContent).toContain('9:30 AM')
  expect(view.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
  fireEvent.click(view.getByRole('button', { name: 'Discard draft & reload' }))
  await view.findByRole('button', { name: 'Edit' })
  expect(view.card().textContent).toContain('9:00 AM')
  expect(loadWorkspace).toHaveBeenCalledTimes(2)
})

it('retains the new trip ID after a failed first save and prevents duplicate submissions', async () => {
  const view = await setup('dalat')
  vi.mocked(workspaceRequest).mockResolvedValue({ trip_id: tripId })
  vi.mocked(saveActivities).mockRejectedValueOnce(new Error('Network failed'))
  fireEvent.click(view.getByRole('button', { name: 'Edit' }))
  fireEvent.click(view.getByRole('button', { name: 'Save' }))
  await view.findByText('Network failed')
  let finish!: (value: Workspace) => void
  vi.mocked(saveActivities).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
  fireEvent.click(view.getByRole('button', { name: 'Save' }))
  fireEvent.click(view.getByRole('button', { name: 'Saving…' }))
  await waitFor(() => expect(saveActivities).toHaveBeenCalledTimes(2))
  expect(workspaceRequest).toHaveBeenCalledTimes(1)
  await act(async () => finish(original))
})

it('edits through the original Itinerary menu and updates Calendar, including later days and comments', async () => {
  const view = await setup()
  vi.mocked(saveActivities).mockImplementation(async (id, revision, activities) => ({ trip_id: id, revision: revision + 1, activities }))
  view.switchTab('Itinerary')
  expect(view.getByRole('button', { name: 'Itinerary actions' })).toBeTruthy()
  expect(view.getAllByRole('button', { name: /Add a place/ })).toHaveLength(6)
  fireEvent.click(view.getByRole('button', { name: 'Actions for Lake' }))
  fireEvent.click(view.getByRole('button', { name: 'Edit details' }))
  const dialog = within(view.getByRole('dialog', { name: 'Edit details' }))
  fireEvent.change(dialog.getByLabelText('Place name'), { target: { value: 'Lake updated' } })
  fireEvent.change(dialog.getByLabelText('Day'), { target: { value: '2' } })
  fireEvent.change(dialog.getByLabelText('Start time'), { target: { value: '11:00' } })
  fireEvent.change(dialog.getByLabelText('End time'), { target: { value: '12:30' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(view.queryByRole('dialog')).toBeNull())
  expect(saveActivities).toHaveBeenLastCalledWith(tripId, 4, expect.arrayContaining([expect.objectContaining({ id: 'lake', day: 2, name: 'Lake updated', start_time: '11:00', end_time: '12:30', place_id: 'place-1', comments: original.activities[0].comments })]))
  fireEvent.click(view.getByRole('button', { name: 'Comments on Lake updated' }))
  expect(view.getByText('Meet here')).toBeTruthy()
  fireEvent.change(view.getByPlaceholderText('Add a comment...'), { target: { value: 'New comment' } })
  fireEvent.click(view.getByRole('button', { name: 'Send comment' }))
  await view.findByText('New comment')
  view.switchTab('Calendar')
  expect(view.card().textContent).toContain('11:00 AM')
  expect(view.card().style.left).toContain('0.25')
  view.switchTab('Itinerary')
  fireEvent.click(view.getByRole('button', { name: 'Actions for Lake updated' }))
  fireEvent.click(view.getByRole('button', { name: 'Remove' }))
  await waitFor(() => expect(view.queryByText('Lake updated')).toBeNull())
  expect(saveActivities).toHaveBeenLastCalledWith(tripId, 6, [expect.objectContaining({ id: 'all-day' })])
  view.switchTab('Calendar')
  expect(view.container.querySelector('[data-calendar-event]')).toBeNull()
})

it('adds a custom activity in Itinerary, saves a UUID, and shows it in Calendar', async () => {
  const view = await setup()
  vi.mocked(saveActivities).mockImplementation(async (id, revision, activities) => ({ trip_id: id, revision: revision + 1, activities }))
  view.switchTab('Itinerary')
  fireEvent.click(view.getAllByRole('button', { name: /Add a place/ })[0])
  fireEvent.click(view.getByRole('button', { name: 'Custom' }))
  fireEvent.change(view.getByPlaceholderText('e.g. Crazy House'), { target: { value: 'Lunch' } })
  fireEvent.change(view.getByLabelText('Start time'), { target: { value: '2027-04-04T12:00' } })
  fireEvent.click(view.getByRole('button', { name: 'Add place' }))
  await waitFor(() => expect(view.queryByRole('dialog')).toBeNull())
  expect(view.getByRole('heading', { name: 'Lunch' })).toBeTruthy()
  const added = vi.mocked(saveActivities).mock.calls[0][2].find((item) => item.name === 'Lunch')!
  expect(added.id).toMatch(/^[a-f\d-]{36}$/)
  expect(added).toMatchObject({ day: 1, start_time: '12:00', end_time: '13:00' })
  view.switchTab('Calendar')
  expect(view.getByText('Lunch')).toBeTruthy()
})

it('keeps an Itinerary edit form and existing schedule on save failure', async () => {
  const view = await setup()
  vi.mocked(saveActivities).mockRejectedValue(new Error('Connection failed'))
  view.switchTab('Itinerary')
  fireEvent.click(view.getByRole('button', { name: 'Actions for Lake' }))
  fireEvent.click(view.getByRole('button', { name: 'Edit details' }))
  const dialog = within(view.getByRole('dialog', { name: 'Edit details' }))
  fireEvent.change(dialog.getByLabelText('Place name'), { target: { value: 'Unsaved name' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(dialog.getByRole('alert').textContent).toContain('Connection failed'))
  expect(dialog.getByLabelText<HTMLInputElement>('Place name').value).toBe('Unsaved name')
  expect(view.getByRole('heading', { name: 'Lake' })).toBeTruthy()
  expect(saveActivities).toHaveBeenCalledTimes(1)
})
