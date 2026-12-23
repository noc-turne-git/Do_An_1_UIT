import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { DiscoverPanel } from '../src/features/chat/components/DiscoverPanel'
import { discoverPlaces } from '../src/features/place/services/placeService'

const fixture = vi.hoisted(() => ({ city: 'Nha Trang', cover: '', suggestedCover: '' }))
vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: (select: (state: { preferences: { city: string } }) => unknown) =>
    select({ preferences: { city: fixture.city } }),
}))
vi.mock('../src/features/trip', () => ({
  useTrips: () => ({ data: [{ id: 'saved-trip-id', name: 'My saved trip', destination: 'Đà Lạt',
    when: '2027-01-03 – 2027-01-05', duration: '', cover: fixture.cover, suggestedCover: fixture.suggestedCover }] }),
}))
vi.mock('../src/features/place/services/placeService', async (importOriginal) => ({
  ...await importOriginal<typeof import('../src/features/place/services/placeService')>(),
  discoverPlaces: vi.fn(),
}))

const geolocationDescriptor = Object.getOwnPropertyDescriptor(navigator, 'geolocation')
afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
  fixture.city = 'Nha Trang'
  fixture.cover = ''
  fixture.suggestedCover = ''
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

it('uses the chosen trip cover and falls back to the itinerary or destination photo', () => {
  fixture.city = ''
  fixture.cover = 'https://example.test/chosen.jpg'
  fixture.suggestedCover = 'https://example.test/stop.jpg'
  const client = renderPanel()
  const card = within(screen.getByRole('link', { name: /My saved trip/ }))
  expect(card.getByRole('presentation').getAttribute('src')).toBe(fixture.cover)
  fireEvent.error(card.getByRole('presentation'))
  expect(card.getByRole('presentation').getAttribute('src')).toBe(fixture.suggestedCover)
  fireEvent.error(card.getByRole('presentation'))
  expect(card.getByRole('presentation').getAttribute('src')).toContain('da-lat-cover.jpg')
  client.clear()
})

it('opens the shared details with the discovery catalog ID and falls back when the same photo fails', async () => {
  const image = 'https://example.test/beach.jpg'
  const photos = [{ url: image, attributions: ['Photo credit'] }]
  vi.mocked(discoverPlaces).mockResolvedValue({ city: 'Nha Trang', places: [{ ...nearbyPlace, photos }] })
  const fetchDetail = vi.fn().mockResolvedValue(Response.json({
    place_id: nearbyPlace.id, name: nearbyPlace.name, latitude: nearbyPlace.latitude, longitude: nearbyPlace.longitude,
    address: 'Catalog address', description: 'Catalog description', photos,
  }))
  vi.stubGlobal('fetch', fetchDetail)
  const client = renderPanel()
  const card = await screen.findByRole('button', { name: /Real coastal place/ })
  const thumbnail = within(card).getByRole('presentation')
  expect(thumbnail.getAttribute('src')).toBe(image)
  card.focus()
  fireEvent.click(card)
  const dialog = within(screen.getByRole('dialog', { name: nearbyPlace.name }))
  expect(await dialog.findByText('Catalog description')).toBeTruthy()
  expect(fetchDetail).toHaveBeenCalledWith('/api/v1/places/real-place', expect.objectContaining({ signal: expect.any(AbortSignal) }))
  expect(dialog.getByText('Catalog address')).toBeTruthy()
  expect(dialog.getByText('Photo credit')).toBeTruthy()
  expect(dialog.getByRole('link', { name: 'Open in Google Maps' }).getAttribute('href')).toContain('12.24%2C109.196')

  const photo = dialog.getByRole('img', { name: nearbyPlace.name })
  expect(photo.getAttribute('src')).toBe(image)
  fireEvent.error(photo)
  expect(dialog.getByText('No photo available')).toBeTruthy()
  expect(dialog.queryByText('Photo credit')).toBeNull()
  fireEvent.error(thumbnail)
  expect(within(card).queryByRole('presentation')).toBeNull()
  fireEvent.click(dialog.getByRole('button', { name: 'Close place details' }))
  fireEvent.animationEnd(screen.getByRole('dialog'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(document.activeElement).toBe(card)
  client.clear()
})
