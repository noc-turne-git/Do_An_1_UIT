import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { DiscoverPanel } from '../src/features/chat/components/DiscoverPanel'
import { discoverPlaces } from '../src/features/place/services/placeService'

const fixture = vi.hoisted(() => ({ city: 'Nha Trang' }))
vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { preferences: { city: string } }) => unknown) =>
    select({ preferences: { city: fixture.city } }),
}))
vi.mock('../src/features/trip', () => ({
  useTrips: () => ({ data: [{ id: 'saved-trip-id', name: 'My saved trip', destination: 'Đà Lạt',
    when: '2027-01-03 – 2027-01-05', duration: '', cover: '' }] }),
}))
vi.mock('../src/features/place/services/placeService', () => ({
  discoverPlaces: vi.fn(),
}))

const geolocationDescriptor = Object.getOwnPropertyDescriptor(navigator, 'geolocation')
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  fixture.city = 'Nha Trang'
  if (geolocationDescriptor) Object.defineProperty(navigator, 'geolocation', geolocationDescriptor)
  else Reflect.deleteProperty(navigator, 'geolocation')
})

const nearbyPlace = { id: 'real-place', name: 'Real coastal place', city: 'Nha Trang',
  category: 'Beach', rating: 4.8, address: null, latitude: 12.24, longitude: 109.196, distance_km: null }

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><DiscoverPanel /></MemoryRouter></QueryClientProvider>)
  return client
}

it('shows only saved trips and discovers catalog places using the profile location', async () => {
  vi.mocked(discoverPlaces).mockResolvedValue({ city: 'Nha Trang', places: [nearbyPlace] })
  const client = renderPanel()
  expect(screen.getByRole('link', { name: /My saved trip/ }).getAttribute('href')).toBe('/trips/saved-trip-id')
  expect(await screen.findByRole('heading', { name: 'For you in Nha Trang' })).toBeTruthy()
  expect(await screen.findByRole('heading', { name: 'Real coastal place' })).toBeTruthy()
  expect(discoverPlaces).toHaveBeenCalledWith({ city: 'Nha Trang' }, expect.any(AbortSignal))
  expect(screen.queryByText('Ho Chi Minh City')).toBeNull()
  expect(screen.queryByText('Nha Trang in two days')).toBeNull()
  client.clear()
})

it('uses browser coordinates only when the user requests location', async () => {
  fixture.city = ''
  Object.defineProperty(navigator, 'geolocation', {
    configurable: true,
    value: { getCurrentPosition: (success: (position: { coords: { latitude: number; longitude: number } }) => void) =>
      success({ coords: { latitude: 11.94132, longitude: 108.44038 } }) },
  })
  vi.mocked(discoverPlaces).mockResolvedValue({ city: null, places: [{ ...nearbyPlace, distance_km: 0.5 }] })
  const client = renderPanel()
  expect(discoverPlaces).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Use current location' }))
  await waitFor(() => expect(discoverPlaces).toHaveBeenCalledWith({ latitude: 11.941, longitude: 108.44 }, expect.any(AbortSignal)))
  expect(await screen.findByRole('heading', { name: 'Real coastal place' })).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'For you nearby' })).toBeTruthy()
  client.clear()
})
