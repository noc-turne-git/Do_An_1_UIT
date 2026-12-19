import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { TripList } from '../src/features/trip/components/TripList'

vi.mock('../src/features/trip/hooks/useTrips', () => ({
  useTrips: () => ({ data: [
    { id: '1', name: 'Finished', startDate: '2026-12-17', endDate: '2026-12-18' },
    { id: '2', name: 'Ongoing', startDate: '2026-12-18', endDate: '2026-12-19' },
    { id: '3', name: 'Future', startDate: '2026-12-21' },
    { id: '4', name: 'Undated' },
  ] }),
}))
vi.mock('../src/features/trip/components/TripCard', () => ({
  TripCard: ({ trip }: { trip: { name: string } }) => <article>{trip.name}</article>,
}))
vi.mock('../src/features/trip/components/NewTripModal', () => ({ NewTripModal: () => null }))

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

it('filters by local end date and includes undated trips only in the full list', () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 11, 19, 0, 15))
  render(<MemoryRouter><TripList /></MemoryRouter>)
  const results = () => screen.getAllByRole('article').map((card) => card.textContent)
  expect(results()).toEqual(['Finished', 'Ongoing', 'Future', 'Undated'])
  fireEvent.click(screen.getByText('Filter'))
  fireEvent.click(screen.getByText('Upcoming'))
  expect(results()).toEqual(['Ongoing', 'Future'])
  fireEvent.click(screen.getByText('Past trips'))
  expect(results()).toEqual(['Finished'])
})
