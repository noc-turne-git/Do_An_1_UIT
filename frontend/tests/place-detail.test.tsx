import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest'
import { SavedPlacesView } from '../src/features/place/components/SavedPlacesView'
import { LocalItineraryBoard } from '../src/features/itinerary/components/LocalItineraryBoard'
import { ItineraryBoard } from '../src/features/itinerary/components/ItineraryBoard'
import { SavedCalendar } from '../src/features/trip/components/SavedTripTabs'
import { TripSchedule } from '../src/features/itinerary/components/TripSchedule'
import { CalendarBoardRefactored } from '../src/features/itinerary/components/CalendarBoard'
import { PlaceDetailPanel } from '../src/features/place/components/PlaceDetailPanel'
import { MemoryRouter } from 'react-router-dom'
import { fetchPlaceDetail, type CatalogMapRow } from '../src/features/place/services/mapPlaceService'
import type { ReactNode } from 'react'

const toggleSaved = vi.hoisted(() => vi.fn())
vi.mock('../src/features/place/hooks/usePlaces', () => ({
  useSavedPlaceCollection: () => ({
    places: [{ id: 'lake-id', name: 'Lake', category: 'Attractions', location: 'Lake address', image: '', rating: '4.5' }],
    toggleSaved, isLoading: false,
  }),
}))
vi.mock('../src/features/place/services/mapPlaceService', () => ({ fetchPlaceDetail: vi.fn() }))

beforeEach(() => { vi.mocked(fetchPlaceDetail).mockResolvedValue(null) })
afterEach(() => { cleanup(); vi.resetAllMocks() })

function setup(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>)
}

async function finishClose() {
  fireEvent.animationEnd(screen.getByRole('dialog'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

it('opens saved Calendar places by exact catalog ID and keeps the visit context', async () => {
  setup(<SavedCalendar place_names={{ 'lake-id': 'Lake' }} itinerary={{
    currency: 'VND', summary: { summary_message: '', price_status: 'VERIFIED_FREE', total_cost: { min: 0, max: 0 } },
    days: [{ day: 2, date: null, activities: [{ place_id: 'lake-id', arrival_time: '09:00', start_time: '09:00', departure_time: '10:00', price_status: 'VERIFIED_FREE', estimated_total_cost: { min: 0, max: 0 }, travel_minutes_from_previous: null }] }],
  }} />)
  fireEvent.click(screen.getByRole('button', { name: 'View details for Lake' }))
  expect(within(screen.getByRole('dialog')).getByText('Day 2 · 09:00 – 10:00')).toBeTruthy()
  await waitFor(() => expect(fetchPlaceDetail).toHaveBeenCalledWith('lake-id', expect.any(AbortSignal)))
  fireEvent.keyDown(document, { key: 'Escape' })
  await finishClose()
  expect(screen.getByText('chưa cung cấp')).toBeTruthy()
})

it('opens timed and all-day places from the workspace Calendar without inventing custom details', async () => {
  setup(<MemoryRouter><TripSchedule tripId="draft-calendar" title="Trip" tab="Calendar" initialWorkspace={{
    trip_id: 'draft-calendar', revision: 0, activities: [
      { id: 'lake-event', place_id: 'lake-id', name: 'Lake', day: 1, start_time: '09:00', end_time: '10:00' },
      { id: 'custom-event', name: 'Meet friends', day: 2, start_time: null, end_time: null },
    ],
  }} /></MemoryRouter>)
  fireEvent.click(screen.getByRole('button', { name: 'View details for Lake' }))
  expect(within(screen.getByRole('dialog')).getByText('Day 1 · 09:00 – 10:00')).toBeTruthy()
  await waitFor(() => expect(fetchPlaceDetail).toHaveBeenCalledWith('lake-id', expect.any(AbortSignal)))
  fireEvent.keyDown(document, { key: 'Escape' })
  await finishClose()
  fireEvent.click(screen.getByRole('button', { name: 'View details for Meet friends' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByText('Day 2 · All day')).toBeTruthy()
  expect(dialog.getByText('Address unavailable')).toBeTruthy()
  expect(fetchPlaceDetail).toHaveBeenCalledTimes(1)
})

it('opens Calendar details on taps and keyboard activation, but not on drag, resize or cancellation', () => {
  const onOpenEvent = vi.fn()
  const onChange = vi.fn()
  const event = { id: 'lake-event', day: 0, startHour: 9, duration: 1, title: 'Lake', type: '' }
  setup(<CalendarBoardRefactored when="" value={[event]} totalDays={2} editable onChange={onChange} onOpenEvent={onOpenEvent} />)
  const card = screen.getByRole('button', { name: 'View details for Lake' })
  const grid = card.parentElement!.parentElement!.parentElement!
  grid.setPointerCapture = vi.fn()
  grid.hasPointerCapture = vi.fn().mockReturnValue(true)
  grid.releasePointerCapture = vi.fn()
  vi.spyOn(grid, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1082, 800))
  const pointer = { pointerId: 1, button: 0, clientX: 100, clientY: 100 }

  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerUp(grid, pointer)
  fireEvent.click(card, { detail: 1 })
  expect(onOpenEvent).toHaveBeenCalledExactlyOnceWith(event)
  expect(onChange).not.toHaveBeenCalled()

  onOpenEvent.mockClear()
  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerUp(grid, { ...pointer, clientY: 140 })
  fireEvent.click(card, { detail: 1 })
  expect(onOpenEvent).not.toHaveBeenCalled()
  expect(onChange).toHaveBeenLastCalledWith([{ ...event, startHour: 9.5 }])

  fireEvent.pointerDown(screen.getByLabelText('Resize Lake'), pointer)
  fireEvent.pointerUp(grid, pointer)
  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerCancel(grid, pointer)
  expect(onOpenEvent).not.toHaveBeenCalled()
  fireEvent.keyDown(card, { key: 'Enter' })
  fireEvent.keyDown(card, { key: ' ' })
  expect(onOpenEvent).toHaveBeenCalledTimes(2)
})

it('opens a saved card from its surface and keeps search, category and focus after closing', async () => {
  setup(<SavedPlacesView />)
  const search = screen.getByRole('textbox', { name: 'Search saved places' })
  fireEvent.change(search, { target: { value: 'Lake' } })
  fireEvent.click(screen.getByRole('button', { name: /Attractions/ }))
  fireEvent.click(screen.getByText('Attractions · Lake address'))
  const dialog = screen.getByRole('dialog', { name: 'Lake' })
  expect(within(dialog).getByText('Lake address')).toBeTruthy()
  expect(fetchPlaceDetail).toHaveBeenCalledWith('lake-id', expect.any(AbortSignal))
  expect(screen.getByRole('heading', { name: 'Your saved places' })).toBeTruthy()
  fireEvent.click(within(dialog).getByRole('button', { name: 'Close place details' }))
  await finishClose()
  expect((search as HTMLInputElement).value).toBe('Lake')
  const trigger = screen.getByRole('button', { name: 'View details for Lake' })
  trigger.focus()
  fireEvent.click(trigger)
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close place details' }))
  fireEvent.keyDown(document, { key: 'Escape' })
  await finishClose()
  expect(document.activeElement).toBe(trigger)
})

it('confirms removal without opening place details', () => {
  const prototype = HTMLDialogElement.prototype
  const originalShow = prototype.showModal
  const originalClose = prototype.close
  onTestFinished(() => {
    prototype.showModal = originalShow
    prototype.close = originalClose
  })
  prototype.showModal = function () { this.setAttribute('open', '') }
  prototype.close = function () { this.removeAttribute('open') }
  setup(<SavedPlacesView />)
  const remove = screen.getByRole('button', { name: 'Remove from saved' })
  fireEvent.click(remove)
  const confirmation = screen.getByRole('dialog', { name: 'Remove from saved places?' })
  expect(toggleSaved).not.toHaveBeenCalled()
  expect(screen.queryByRole('dialog', { name: 'Lake' })).toBeNull()
  fireEvent.click(within(confirmation).getByRole('button', { name: 'Keep place' }))
  expect(toggleSaved).not.toHaveBeenCalled()
  fireEvent.click(remove)
  fireEvent.click(within(confirmation).getByRole('button', { name: 'Remove place' }))
  expect(toggleSaved).toHaveBeenCalledExactlyOnceWith('lake-id')
  expect(fetchPlaceDetail).not.toHaveBeenCalled()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('closes only details and retains the itinerary, its controls and an open comment draft', async () => {
  const onSave = vi.fn()
  setup(<LocalItineraryBoard duration="2 days" showSampleData={false} onSave={onSave} dayCount={2}
    activities={[{ id: 'stop', place_id: 'lake-id', name: 'Lake', day: 2, start_time: '09:00', end_time: '10:00' }]} />)
  fireEvent.click(screen.getByRole('button', { name: 'Comments on Lake' }))
  const draft = screen.getByPlaceholderText('Add a comment...')
  fireEvent.change(draft, { target: { value: 'Meet here tomorrow' } })
  fireEvent.click(screen.getByRole('button', { name: 'View details for Lake' }))
  expect(within(screen.getByRole('dialog')).getByText('Day 2 · 09:00 – 10:00')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Close place details' }))
  await finishClose()
  expect(screen.getByRole('region', { name: 'Itinerary' })).toBeTruthy()
  expect((draft as HTMLInputElement).value).toBe('Meet here tomorrow')
  expect(screen.getByRole('button', { name: 'Actions for Lake' })).toBeTruthy()
  expect(onSave).not.toHaveBeenCalled()
})

it('opens custom stops without a catalog lookup or invented details', () => {
  setup(<LocalItineraryBoard duration="1 day" activities={[{ id: 'custom', name: 'Meet friends', day: 1, start_time: null, end_time: null }]} />)
  fireEvent.click(screen.getByRole('button', { name: 'View details for Meet friends' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByText('Day 1 · All day')).toBeTruthy()
  expect(dialog.getByText('Address unavailable')).toBeTruthy()
  expect(fetchPlaceDetail).not.toHaveBeenCalled()
})

it('loads catalog details by exact ID for a saved itinerary and keeps travel controls unchanged', async () => {
  vi.mocked(fetchPlaceDetail).mockResolvedValue({
    place_id: 'lake-id', name: 'Lake', address: 'Catalog address', rating: 4.8, user_rating_count: 12,
    latitude: 11.5, longitude: 108.5, category: 'attraction', photos: [], description: 'A lake in the city.',
    opening_hours: '09:00–18:00', opening_hours_verified: true,
    price: { min: 0, max: 0, price_status: 'VERIFIED_FREE', currency: 'VND' },
  } as unknown as CatalogMapRow & { description: string })
  setup(<ItineraryBoard place_names={{ 'lake-id': 'Lake' }} itinerary={{
    currency: 'VND', summary: { summary_message: '', price_status: 'VERIFIED_FREE', total_cost: { min: 0, max: 0 } },
    days: [{ day: 1, date: '2027-01-01', activities: [{ place_id: 'lake-id', arrival_time: '09:00', start_time: '09:00', departure_time: '10:00', price_status: 'VERIFIED_FREE', estimated_total_cost: { min: 0, max: 0 }, travel_minutes_from_previous: null }] }],
  }} />)
  fireEvent.click(screen.getByRole('button', { name: 'Travel details' }))
  fireEvent.click(screen.getByRole('button', { name: 'View details for Lake' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(await dialog.findByText('Catalog address')).toBeTruthy()
  expect(dialog.getByText('A lake in the city.')).toBeTruthy()
  expect(dialog.getByText('09:00–18:00')).toBeTruthy()
  expect(dialog.getByRole('link', { name: 'Open in Google Maps' }).getAttribute('href')).toContain('11.5%2C108.5')
  fireEvent.keyDown(document, { key: 'Escape' })
  await finishClose()
  expect(screen.getByRole('button', { name: 'Travel details' }).getAttribute('aria-pressed')).toBe('false')
  expect(screen.getByRole('heading', { name: 'Day 1' })).toBeTruthy()
})

it('shows the catalog house number and street separately when the address contains both', async () => {
  vi.mocked(fetchPlaceDetail).mockResolvedValue({
    place_id: 'lake-id', name: 'Lake', address: '50 Hàng Bạc, Hoàn Kiếm, Hà Nội', rating: null,
    user_rating_count: null, latitude: null, longitude: null, category: 'attraction', photos: [],
    opening_hours: null, opening_hours_verified: null, price: null, description: null,
  } as unknown as CatalogMapRow & { description: string | null })
  setup(<PlaceDetailPanel selection={{ placeId: 'lake-id', name: 'Lake' }} onClose={vi.fn()} />)
  const dialog = screen.getByRole('dialog')
  const houseNumber = await within(dialog).findByText('House number:')
  expect(houseNumber.parentElement?.textContent).toContain('50')
  const street = within(dialog).getByText('Street:')
  expect(street.parentElement?.textContent).toContain('Hàng Bạc')
})

it('keeps available place data on a lookup error and supports retry', async () => {
  vi.mocked(fetchPlaceDetail).mockRejectedValueOnce(new Error('Offline')).mockResolvedValueOnce(null)
  setup(<SavedPlacesView />)
  fireEvent.click(screen.getByRole('button', { name: 'View details for Lake' }))
  const dialog = within(screen.getByRole('dialog'))
  expect(await dialog.findByRole('alert')).toBeTruthy()
  expect(dialog.getByText('Lake address')).toBeTruthy()
  fireEvent.click(dialog.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(dialog.queryByRole('alert')).toBeNull())
  expect(fetchPlaceDetail).toHaveBeenCalledTimes(2)
})
