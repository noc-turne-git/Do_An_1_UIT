import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ItineraryBoard } from '../src/features/itinerary/components/ItineraryBoard'
import { SavedCalendar } from '../src/features/trip/components/SavedTripTabs'
import { TripSchedule } from '../src/features/itinerary/components/TripSchedule'
import type { SavedItinerary } from '../src/features/itinerary/services/itineraryService'

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: unknown) => unknown) => select({ user: { id: 'user' } }),
}))

afterEach(cleanup)

const saved: SavedItinerary = { place_names: { lake: 'A lake' }, itinerary: {
  currency: 'VND', summary: { price_status: 'ESTIMATED', total_cost: { min: 10, max: 20 }, summary_message: '' },
  days: [{ day: 1, date: '2026-12-20', departure_time: '08:50', activities: [{
    place_id: 'lake', kind: 'visit', arrival_time: '09:00', start_time: '09:00', departure_time: '10:00',
    travel_minutes_from_previous: 10, price_status: 'ESTIMATED', estimated_total_cost: { min: 10, max: 20 },
  }], time_blocks: [{ kind: 'rest', start_time: '10:00', end_time: '11:00' },
    { kind: 'free_time', start_time: '19:00', end_time: null }] }],
} }

it('keeps solver gaps out of the saved activity list and calendar', () => {
  const before = JSON.stringify(saved)
  const view = render(<ItineraryBoard {...saved} />)
  expect(screen.queryByText('Depart')).toBeNull()
  expect(screen.queryByLabelText('Rest and free time')).toBeNull()
  expect(screen.getByText('A lake')).toBeTruthy()
  expect(view.container.textContent).not.toContain('22:00')
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
  expect(JSON.stringify(saved)).toBe(before)
  view.rerender(<SavedCalendar {...saved} />)
  expect(screen.queryByText(/Free time \/ unwind/)).toBeNull()
})

it('keeps the editable calendar limited to workspace activities', () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const workspace = { trip_id: '00000000-0000-4000-8000-000000000001', revision: 1,
    activities: [{ id: 'a', name: 'A lake', place_id: 'lake', day: 1, start_time: '09:00', end_time: '10:00' }] }
  const element = (start: string) => <QueryClientProvider client={client}><MemoryRouter>
    <TripSchedule tripId={workspace.trip_id} title="Trip" tab="Calendar" generated={saved}
      initialWorkspace={{ ...workspace, activities: [{ ...workspace.activities[0], start_time: start }] }} />
  </MemoryRouter></QueryClientProvider>
  const view = render(element('09:00'))
  expect(view.container.querySelector('[data-calendar-event="schedule-block-1-0"]')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  expect(view.container.querySelector('[data-calendar-event="schedule-block-1-0"]')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(view.container.querySelector('[data-calendar-event="schedule-block-1-0"]')).toBeNull()
  view.unmount()
  client.clear()
})
