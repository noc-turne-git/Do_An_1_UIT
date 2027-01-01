// @vitest-environment jsdom
import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { ItineraryBoard } from '../src/features/itinerary/components/ItineraryBoard'
import type { SavedItinerary } from '../src/features/itinerary/services/itineraryService'

test('shows saved place names and distinguishes free, unknown and estimated costs', () => {
  const times = {
    arrival_time: '10:00', start_time: '10:00', departure_time: '11:00',
    travel_minutes_from_previous: null,
  }
  const saved: SavedItinerary = {
    place_names: { 'from-handoff': 'A market', park: 'A park', museum: 'A museum' },
    itinerary: {
      currency: 'VND',
      summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: { min: 0, max: 60_000 } },
      days: [{
        day: 1, date: '2027-01-20',
        activities: [
          { ...times, place_id: 'from-handoff', price_status: 'ESTIMATED', estimated_total_cost: { min: 0, max: 60_000 } },
          { ...times, place_id: 'park', price_status: 'VERIFIED_FREE', estimated_total_cost: { min: 0, max: 0 } },
          { ...times, place_id: 'museum', price_status: 'UNKNOWN', estimated_total_cost: null },
        ],
      }],
    },
  }
  render(<ItineraryBoard {...saved} />)
  expect(screen.getByText('A market')).toBeTruthy()
  expect(screen.getAllByText(/Estimated 0–60.000 VND/)).toHaveLength(2)
  expect(screen.getByText('Free')).toBeTruthy()
  expect(screen.getByText('Cost unknown')).toBeTruthy()
  expect(screen.queryByText(/excluding transport/)).toBeNull()
})

test('words the road access of each stop by whether its visit includes the cable car', () => {
  const stop = (place_id: string) => ({ place_id, kind: 'visit' as const, arrival_time: '10:00', start_time: '10:00',
    departure_time: '11:00', price_status: 'ESTIMATED' as const, estimated_total_cost: null, travel_minutes_from_previous: null })
  render(<ItineraryBoard place_names={{ bana: 'Bà Nà', mun: 'Hòn Mun' }} itinerary={{
    currency: 'VND',
    summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: null },
    road_access_points: {
      bana: { latitude: 16, longitude: 108, label: 'Ga cáp treo Suối Mơ', visit_includes_cable_car: true },
      mun: { latitude: 12.2, longitude: 109.2, label: 'Bến tàu' },
    },
    days: [{ day: 1, date: null, activities: [stop('bana'), stop('mun')] }],
  }} />)
  const note = (name: string) => screen.getByRole('button', { name: `View details for ${name}` }).closest('li')!.textContent
  expect(note('Bà Nà')).toContain('Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, chưa gồm thời gian xếp hàng.')
  expect(note('Bà Nà')).not.toContain('đi tàu')
  expect(note('Hòn Mun')).toContain('Đường bộ đến Bến tàu. Chưa tính chặng đi tàu.')
})

test('labels a saved total that excludes transport', () => {
  render(<ItineraryBoard place_names={{}} itinerary={{
    currency: 'VND',
    budget_cost_categories: ['food', 'attraction_tickets'],
    summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: { min: 50_000, max: 60_000 } },
    days: [],
  }} />)
  expect(screen.getByText(/Estimated in-scope cost \(excluding transport\)/)).toBeTruthy()
})

test('uses a place image when the saved itinerary provides one', () => {
  render(<ItineraryBoard place_names={{ park: 'A park' }} place_images={{ park: 'https://example.com/park.jpg' }} itinerary={{
    currency: 'VND',
    summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: { min: 0, max: 0 } },
    days: [{ day: 1, date: null, activities: [{
      place_id: 'park', kind: 'visit', arrival_time: '10:00', start_time: '10:00', departure_time: '11:00',
      price_status: 'ESTIMATED', estimated_total_cost: null, travel_minutes_from_previous: null,
    }] }],
  }} />)
  expect(document.querySelector('img[src="https://example.com/park.jpg"]')).not.toBeNull()
})


test('shows a verified source beside a trip estimate and labels transit estimates', () => {
  render(<ItineraryBoard place_names={{ hotel: 'A hotel', park: 'A park', gallery: 'A gallery' }} itinerary={{
    currency: 'VND',
    summary: { summary_message: '', price_status: 'ESTIMATED', total_cost: { min: 40_000, max: 40_000 },
      total_travel_minutes: 22 },
    routing_estimate: { mode: 'public_transport', total_distance_m: 1668 },
    price_snapshots: {
      hotel: { source_status: 'VERIFIED_PRICE', source_urls: ['https://example.com/rates'], conditions: ['Per room'] },
      park: { source_status: 'ESTIMATED_FREE', source_urls: [], conditions: [] },
      gallery: { source_status: 'UNKNOWN', evaluated_status: 'UNKNOWN', source_urls: [], conditions: [] },
    },
    days: [{ day: 1, date: '2027-01-20', activities: [
      { place_id: 'hotel', kind: 'check_in', arrival_time: '10:00', start_time: '10:00', departure_time: '10:30',
        price_status: 'ESTIMATED', estimated_total_cost: { min: 40_000, max: 40_000 }, travel_minutes_from_previous: null },
      { place_id: 'park', kind: 'visit', arrival_time: '10:52', start_time: '10:52', departure_time: '11:30',
        price_status: 'ESTIMATED_FREE', estimated_total_cost: { min: 0, max: 0 }, travel_minutes_from_previous: 22 },
    ] }],
  }} />)
  expect(screen.getByText('Verified source price')).toBeTruthy()
  expect(screen.getByText('Per room').closest('details')).toBeTruthy()
  expect(screen.getByText('Source').getAttribute('href')).toBe('https://example.com/rates')
  expect(screen.getAllByText(/Estimated 40.000 VND/)).toHaveLength(2)
  expect(screen.getByText('Estimated free')).toBeTruthy()
  expect(screen.getByText('Estimated free admission')).toBeTruthy()
  expect(screen.getByText('Unscheduled places with unknown costs')).toBeTruthy()
  expect(screen.getByText('A gallery')).toBeTruthy()
  expect(screen.getByText(/1,668 km.*Routes, stops, service areas and schedules are unverified/)).toBeTruthy()
})
