import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TripMap } from '../src/features/map/components/TripMap'
import type { MapPlace } from '../src/features/map/types'
import * as workspace from '../src/features/itinerary/services/workspaceService'
import { SavedItineraryMap, SavedTripMap, TripMapPanel } from '../src/features/trip/components/TripMapPanel'
import { TripWorkspace } from '../src/features/trip/components/TripWorkspace'
import { getTripWorkspaceView } from '../src/features/trip/services/savedTripView'
import type { SavedItinerary } from '../src/features/itinerary/services/itineraryService'
import { MemoryRouter } from 'react-router-dom'
import * as roadRoutes from '../src/features/trip/map/roadRoutes'
import { DAY_COLORS } from '../src/features/map/model'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ExploreView } from '../src/features/place/components/ExploreView'
import type { CatalogMapRow } from '../src/features/place/services/mapPlaceService'
import { useAuthStore } from '../src/features/auth/store/useAuthStore'

const engine = vi.hoisted(() => ({ maps: [] as FakeMap[], popups: [] as HTMLElement[], fetchPlaces: vi.fn(), fetchAreas: vi.fn(), fetchIndex: vi.fn(), fetchDetail: vi.fn() }))
vi.mock('../src/features/place/services/mapPlaceService', () => ({ fetchMapPlaces: engine.fetchPlaces, fetchMapAreas: engine.fetchAreas, fetchPlaceIndex: engine.fetchIndex, fetchPlaceDetail: engine.fetchDetail }))
type Listener = (...args: unknown[]) => void
class FakeMap {
  handlers = new Map<string, Listener[]>()
  sources = new Map<string, { data: { features: { properties: { placeId: string } }[] }; setData: ReturnType<typeof vi.fn>; getClusterExpansionZoom: ReturnType<typeof vi.fn> }>()
  container: HTMLElement
  remove = vi.fn()
  fitBounds = vi.fn()
  easeTo = vi.fn()
  jumpTo = vi.fn()
  constructor(options: { container: HTMLElement }) { this.container = options.container; engine.maps.push(this) }
  on(event: string, layerOrHandler: string | Listener, handler?: Listener) {
    const key = typeof layerOrHandler === 'string' ? `${event}:${layerOrHandler}` : event
    this.handlers.set(key, [...(this.handlers.get(key) ?? []), handler ?? layerOrHandler as Listener])
  }
  emit(event: string, payload?: unknown) { this.handlers.get(event)?.forEach((handler) => handler(payload)) }
  addControl = vi.fn()
  addSource(id: string, options: { data: { features: { properties: { placeId: string } }[] } }) {
    const source = { data: options.data, setData: vi.fn((data) => { source.data = data }), getClusterExpansionZoom: vi.fn(async () => 13) }
    this.sources.set(id, source)
  }
  addLayer = vi.fn()
  getSource(id: string) { return this.sources.get(id) }
  isSourceLoaded() { return true }
  querySourceFeatures(id: string) { return this.sources.get(id)?.data.features ?? [] }
  getCanvas() { return this.container }
  getZoom() { return 10 }
  resize() {}
}

vi.mock('maplibre-gl', () => ({
  setWorkerUrl: vi.fn(), Map: class { constructor(options: { container: HTMLElement }) { return new FakeMap(options) } },
  NavigationControl: class {}, AttributionControl: class {}, FullscreenControl: class {},
  LngLatBounds: class { extend() {} },
  Marker: class {
    element: HTMLElement
    coordinates = [0, 0]
    constructor({ element }: { element: HTMLElement }) { this.element = element }
    setLngLat(coordinates: number[]) { this.coordinates = coordinates; return this }
    getLngLat() { return { lng: this.coordinates[0], lat: this.coordinates[1] } }
    addTo(map: FakeMap) { map.container.append(this.element); return this }
    getElement() { return this.element }
    remove() { this.element.remove() }
  },
  Popup: class {
    element?: HTMLElement
    close?: Listener
    setLngLat() { return this }
    setDOMContent(element: HTMLElement) { this.element = element; return this }
    addTo(map: FakeMap) { map.container.append(this.element!); engine.popups.push(this.element!); return this }
    on(_event: string, listener: Listener) { this.close = listener }
    off() { this.close = undefined }
    remove() { this.element?.remove(); this.close?.() }
  },
}))

const places: MapPlace[] = [{ id: 'hotel', name: 'Khách sạn mẫu UI', latitude: 16, longitude: 108, category: 'hotel',
  address: 'Địa chỉ mẫu', cost: '500.000 VND', openingHours: '24/7', rating: 4.5, reviewCount: 12, image: { url: 'https://example.com/image.jpg', attribution: 'Ảnh kiểm thử' } },
{ id: 'cafe', name: 'Quán mẫu UI', latitude: 16.1, longitude: 108.1, category: 'cafe' }]

const catalogRow: CatalogMapRow = { place_id: 'db-hon', name: 'Hon Chong Promontory', area_id: 'nha_trang', category: 'attraction',
  primary_taxonomy: null, taxonomy_tags: [], types: ['tourist_attraction'], latitude: 12.27, longitude: 109.205,
  address: 'Địa chỉ từ catalog', rating: 4.5, user_rating_count: 12, source: 'curated_csv', photos: [],
  opening_hours: null, opening_hours_verified: null, price: null }
const exploreRows = [catalogRow,
  { ...catalogRow, place_id: 'db-po', name: 'Po Nagar Cham Towers' },
  { ...catalogRow, place_id: 'db-food', name: 'Nhà hàng trong catalog', category: 'restaurant', types: ['restaurant'] },
  { ...catalogRow, place_id: 'db-no-coordinates', name: 'Quán chưa có tọa độ', category: 'cafe', types: ['cafe'], latitude: null }]

function explorePage(entry = '/explore?area=nha_trang') {
  return <MemoryRouter initialEntries={[entry]}><ExploreView /></MemoryRouter>
}

beforeEach(() => {
  engine.maps.length = 0
  engine.popups.length = 0
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  engine.fetchPlaces.mockReset()
  engine.fetchDetail.mockReset().mockResolvedValue(null)
  engine.fetchAreas.mockReset().mockResolvedValue(['nha_trang', 'da_lat'])
  useAuthStore.setState({ preferences: {} })
  vi.spyOn(roadRoutes, 'fetchRoadRoutes').mockResolvedValue([])
})
afterEach(async () => { cleanup(); await act(async () => {}); vi.unstubAllGlobals(); vi.restoreAllMocks() })

async function loadMap() {
  const map = engine.maps.at(-1)!
  await act(async () => map.emit('load'))
  await act(async () => map.emit('render'))
  return map
}

it('selects a keyboard-accessible hotel marker, renders a safe popup and cleans up the map', async () => {
  const select = vi.fn()
  const openDetails = vi.fn()
  const view = render(<TripMap places={places} onSelectPlace={select} onOpenPlaceDetails={openDetails} />)
  const map = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: /Khách sạn mẫu UI · Khách sạn/ }))
  expect(select).toHaveBeenLastCalledWith(places[0])
  expect(await screen.findByRole('heading', { name: places[0].name })).toBeTruthy()
  expect(screen.getByText('500.000 VND')).toBeTruthy()
  expect(screen.queryByText('24/7')).toBeNull()
  expect(screen.getByText(/4.5 \/ 5/)).toBeTruthy()
  expect(screen.getByRole('img', { name: places[0].name }).getAttribute('src')).toBe('https://example.com/image.jpg')
  expect(screen.getByText('Ảnh kiểm thử')).toBeTruthy()
  expect(openDetails).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: `View details for ${places[0].name}` }))
  expect(openDetails).toHaveBeenCalledExactlyOnceWith(places[0])
  fireEvent.click(screen.getByRole('img', { name: places[0].name }))
  expect(openDetails).toHaveBeenCalledTimes(2)
  view.unmount()
  await act(async () => {})
  expect(map.remove).toHaveBeenCalledOnce()
  expect(engine.popups[0].isConnected).toBe(false)
})

it('opens trip-map details only from the preview and preserves the map, camera, popup and day filter on close', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(<QueryClientProvider client={client}><TripMapPanel destination="Da Lat" data={{
    places, days: [{ id: '2', label: 'Ngày 2', placeIds: ['hotel'] }],
  }} /></QueryClientProvider>)
  const map = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: 'Ngày 2' }))
  await act(async () => map.emit('render'))
  fireEvent.click(screen.getByRole('button', { name: /Khách sạn mẫu UI · Khách sạn/ }))
  expect(await screen.findByText('Xem chi tiết →')).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(engine.fetchDetail).not.toHaveBeenCalled()
  const popup = engine.popups.at(-1)!
  const cameraCalls = map.easeTo.mock.calls.length
  fireEvent.click(within(popup).getByRole('button', { name: `View details for ${places[0].name}` }))
  const dialog = within(screen.getByRole('dialog', { name: places[0].name }))
  expect(dialog.getByText('24/7')).toBeTruthy()
  expect(engine.fetchDetail).toHaveBeenCalledWith('hotel', expect.any(AbortSignal))
  fireEvent.click(dialog.getByRole('button', { name: 'Close place details' }))
  fireEvent.animationEnd(screen.getByRole('dialog'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(popup.isConnected).toBe(true)
  expect(screen.getByRole('button', { name: 'Ngày 2' }).getAttribute('aria-pressed')).toBe('true')
  expect(map.easeTo).toHaveBeenCalledTimes(cameraCalls)
  expect(engine.maps).toHaveLength(1)
  expect(map.remove).not.toHaveBeenCalled()
})

it('opens the same details panel from the Explore map preview without losing controlled selection', async () => {
  engine.fetchPlaces.mockResolvedValue(exploreRows)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  await screen.findByRole('button', { name: 'View details for Hon Chong Promontory' })
  const map = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: /Hon Chong Promontory · Tham quan/ }))
  const popup = await screen.findByText('Xem chi tiết →')
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(popup)
  const dialog = screen.getByRole('dialog', { name: 'Hon Chong Promontory' })
  expect(dialog.closest('.explore-detail-slot')).toBeTruthy()
  expect(screen.getByRole('complementary', { name: 'Explore map' }).contains(dialog)).toBe(false)
  expect(engine.fetchDetail).toHaveBeenCalledWith('db-hon', expect.any(AbortSignal))
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.animationEnd(screen.getByRole('dialog'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(popup.isConnected).toBe(true)
  expect(map.remove).not.toHaveBeenCalled()
  expect(engine.maps).toHaveLength(1)
})

it('synchronizes controlled selection, filters a day and replaces source data without recreating WebGL', async () => {
  const select = vi.fn()
  const days = [{ id: '1', label: 'Ngày thử', placeIds: ['cafe'] }]
  const view = render(<TripMap places={places} days={days} selectedPlaceId={null} onSelectPlace={select} />)
  const map = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: /Khách sạn mẫu UI · Khách sạn/ }))
  expect(select).toHaveBeenLastCalledWith(places[0])
  expect(screen.queryByRole('heading', { name: places[0].name })).toBeNull()
  view.rerender(<TripMap places={places} days={days} selectedPlaceId="hotel" onSelectPlace={select} />)
  expect(await screen.findByRole('heading', { name: places[0].name })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Ngày thử' }))
  expect(select).toHaveBeenLastCalledWith(null)
  expect(map.getSource('trip-places')!.data.features.map((feature) => feature.properties.placeId)).toEqual(['cafe'])
  await act(async () => map.emit('render'))
  expect(screen.queryByRole('button', { name: /Khách sạn mẫu UI · Khách sạn/ })).toBeNull()
  expect(engine.maps).toHaveLength(1)
})

it('expands a native cluster and omits invalid coordinates without inventing positions', async () => {
  render(<TripMap places={[...places, { id: 'invalid', name: 'Invalid', latitude: 999, longitude: 100 }]} />)
  const map = await loadMap()
  expect(map.getSource('trip-places')!.data.features).toHaveLength(2)
  await act(async () => map.emit('click:trip-clusters', { features: [{ geometry: { type: 'Point', coordinates: [108, 16] }, properties: { cluster_id: 42 } }] }))
  await waitFor(() => expect(map.easeTo).toHaveBeenCalledWith({ center: [108, 16], zoom: 13 }))
})

it('synchronizes list selection and searches or filters the same source used by markers', async () => {
  render(<TripMap places={places} />)
  const map = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: 'Chọn địa điểm Khách sạn mẫu UI' }))
  expect(await screen.findByRole('heading', { name: places[0].name })).toBeTruthy()
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'quan mau' } })
  expect(map.getSource('trip-places')!.data.features.map((feature) => feature.properties.placeId)).toEqual(['cafe'])
  expect(screen.queryByRole('heading', { name: places[0].name })).toBeNull()
  fireEvent.change(screen.getByLabelText('Lọc loại địa điểm'), { target: { value: 'hotel' } })
  expect(map.getSource('trip-places')!.data.features).toHaveLength(0)
  fireEvent.click(screen.getByLabelText('Xóa tìm kiếm và bộ lọc loại'))
  expect(map.getSource('trip-places')!.data.features).toHaveLength(2)
  expect(map.addLayer).toHaveBeenCalledWith(expect.objectContaining({ id: 'trip-place-names', minzoom: 14 }))
  expect(map.addControl).toHaveBeenCalledTimes(3)
})

it('loads existing database places, keeps sample days opt-in and prefers supplied trip data', async () => {
  engine.fetchPlaces.mockResolvedValue(places.map((place) => ({ place_id: place.id, name: place.name,
    latitude: place.latitude, longitude: place.longitude, types: [place.category], category: place.category,
    taxonomy_tags: [], primary_taxonomy: null, photos: [], opening_hours: null, price: null })))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const wrap = (data?: { places: MapPlace[] }) => <QueryClientProvider client={client}><TripMapPanel destination="Da Lat, Vietnam" data={data} /></QueryClientProvider>
  const view = render(wrap())
  const map = await loadMap()
  await waitFor(() => expect(map.getSource('trip-places')!.data.features).toHaveLength(2))
  expect(engine.fetchPlaces).toHaveBeenCalledWith(['da_lat'], expect.any(AbortSignal))
  expect(map.jumpTo).toHaveBeenCalledWith(expect.objectContaining({ center: [108.442, 11.942] }))
  expect(screen.queryByRole('navigation', { name: 'Lọc ngày tham quan' })).toBeNull()
  fireEvent.click(screen.getByLabelText('Thử lịch trình mẫu theo ngày'))
  expect(screen.getByText('Lịch trình mẫu kiểm thử.')).toBeTruthy()
  expect(screen.getByRole('navigation', { name: 'Lọc ngày tham quan' })).toBeTruthy()
  fireEvent.click(screen.getByLabelText('Thử lịch trình mẫu theo ngày'))
  expect(screen.queryByRole('navigation', { name: 'Lọc ngày tham quan' })).toBeNull()
  view.rerender(wrap({ places }))
  expect(map.getSource('trip-places')!.data.features).toHaveLength(2)
  view.unmount()
  client.clear()
})

it('reports tile errors and rebuilds the map when retrying', async () => {
  render(<TripMap places={places} />)
  const map = await loadMap()
  await act(async () => map.emit('error'))
  expect(screen.getByRole('alert').textContent).toContain('Không tải được')
  fireEvent.click(screen.getByRole('button', { name: 'Tải lại' }))
  expect(map.remove).toHaveBeenCalledOnce()
  expect(engine.maps).toHaveLength(2)
  await loadMap()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('shares Explore card selection and search results with the real map source', async () => {
  engine.fetchPlaces.mockResolvedValue(exploreRows)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  await waitFor(() => expect(engine.maps).toHaveLength(1))
  const map = await loadMap()
  await waitFor(() => expect(map.getSource('trip-places')!.data.features).toHaveLength(3))
  expect(engine.fetchPlaces).toHaveBeenCalledWith(['nha_trang'], expect.any(AbortSignal))
  expect(screen.getByText('Chưa có tọa độ trên bản đồ')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Show Quán chưa có tọa độ on map' })).toBeNull()
  expect(screen.queryByRole('complementary', { name: 'Danh sách địa điểm trên bản đồ' })).toBeNull()
  const card = screen.getByRole('button', { name: 'View details for Hon Chong Promontory' })
  fireEvent.click(card)
  expect(screen.getByRole('dialog', { name: 'Hon Chong Promontory' })).toBeTruthy()
  await waitFor(() => expect(map.easeTo).toHaveBeenCalledWith(expect.objectContaining({ center: [109.205, 12.27] })))
  fireEvent.keyDown(document, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  fireEvent.change(screen.getByLabelText('Search places'), { target: { value: 'Po Nagar' } })
  expect(map.getSource('trip-places')!.data.features.map((feature) => feature.properties.placeId)).toEqual(['db-po'])
  expect(screen.queryByRole('heading', { name: 'Hon Chong Promontory' })).toBeNull()
  await act(async () => map.emit('render'))
  fireEvent.click(screen.getByRole('button', { name: /Po Nagar Cham Towers · Tham quan/ }))
  await act(async () => map.emit('render'))
  expect(screen.getByRole('button', { name: /Po Nagar Cham Towers · Tham quan/ }).getAttribute('aria-pressed')).toBe('true')
  view.unmount()
  client.clear()
})

it('leaves the area unset for a guest and uses the profile city when available', async () => {
  engine.fetchAreas.mockResolvedValue(['can_tho', 'nha_trang', 'da_lat'])
  engine.fetchPlaces.mockResolvedValue(exploreRows)
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>{explorePage('/explore')}</QueryClientProvider>)

  expect(await screen.findByRole('button', { name: 'Choose a location' })).toBeTruthy()
  expect(screen.getByRole('complementary', { name: 'Explore map' })).toBeTruthy()
  expect(engine.fetchPlaces).not.toHaveBeenCalled()

  act(() => useAuthStore.setState({ preferences: { city: 'Nha Trang, Khánh Hòa' } }))
  expect(await screen.findByRole('button', { name: 'Nha Trang' })).toBeTruthy()
  expect(engine.fetchPlaces).toHaveBeenCalledExactlyOnceWith(['nha_trang'], expect.any(AbortSignal))

  fireEvent.click(screen.getByRole('button', { name: 'Nha Trang' }))
  fireEvent.click(screen.getByRole('button', { name: 'Da Lat' }))
  expect(await screen.findByRole('button', { name: 'Da Lat' })).toBeTruthy()
  expect(engine.fetchPlaces).toHaveBeenLastCalledWith(['da_lat'], expect.any(AbortSignal))
})

it('opens a card without coordinates or a working photo even when the basemap fails', async () => {
  const missingLocation = exploreRows[3]
  engine.fetchPlaces.mockResolvedValue([{ ...missingLocation, photos: { url: 'https://example.test/place.jpg' } }])
  engine.fetchDetail.mockResolvedValue({ ...missingLocation, description: 'Catalog description' })
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  const button = await screen.findByRole('button', { name: `View details for ${missingLocation.name}` })
  await waitFor(() => expect(engine.maps).toHaveLength(1))
  const map = engine.maps[0]
  await act(async () => map.emit('error'))
  const card = within(button.closest('article')!)
  fireEvent.error(card.getByRole('presentation'))
  expect(card.getByText('Chưa có ảnh')).toBeTruthy()
  fireEvent.click(button)
  const dialog = within(screen.getByRole('dialog', { name: missingLocation.name }))
  expect(await dialog.findByText('Catalog description')).toBeTruthy()
  expect(engine.fetchDetail).toHaveBeenCalledWith(missingLocation.place_id, expect.any(AbortSignal))
  expect(screen.getByRole('alert').textContent).toContain('Không tải được')
  expect(map.remove).not.toHaveBeenCalled()
})

it('opens the best geocoded match across areas on Enter and allows a manual area change', async () => {
  const local = { ...catalogRow, area_id: 'da_lat', name: 'Cafe Po Nagar', place_id: 'local' }
  const target = { ...catalogRow, name: 'Pô Nagar', place_id: 'target' }
  engine.fetchAreas.mockResolvedValue(['da_lat', 'nha_trang'])
  engine.fetchPlaces.mockImplementation(async ([area]) => area === 'da_lat' ? [local] : [target])
  engine.fetchIndex.mockResolvedValue([
    { ...target, latitude: null, place_id: 'missing' },
    { ...target, types: ['restaurant'], place_id: 'restaurant' }, local, target,
  ])
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>{explorePage('/explore?area=da_lat')}</QueryClientProvider>)
  const picker = await screen.findByRole('button', { name: 'Da Lat' })
  expect(picker.closest('header')?.textContent).toContain('KHÁM PHÁ TRÊN BẢN ĐỒ')
  await loadMap()
  fireEvent.click(screen.getByRole('button', { name: 'Experiences' }))
  const input = screen.getByLabelText('Search places')
  fireEvent.change(input, { target: { value: 'po nagar' } })
  expect(engine.fetchIndex).not.toHaveBeenCalled()
  fireEvent.keyDown(input, { key: 'Enter' })
  await screen.findByRole('button', { name: 'Nha Trang' })
  // Wait for the new area's catalog before emitting load on its map instance.
  await screen.findByRole('button', { name: 'View details for Pô Nagar' })
  const map = await loadMap()
  await waitFor(() => expect(map.easeTo).toHaveBeenCalledWith(expect.objectContaining({ center: [109.205, 12.27] })))
  fireEvent.click(screen.getByRole('button', { name: 'Nha Trang' }))
  fireEvent.click(screen.getByRole('button', { name: 'Da Lat' }))
  expect((input as HTMLInputElement).value).toBe('')
  expect(await screen.findByRole('button', { name: 'View details for Cafe Po Nagar' })).toBeTruthy()
})

it('changes Explore destination and reads its catalog without retaining old markers', async () => {
  engine.fetchPlaces.mockImplementation(async (areaIds: string[]) => areaIds[0] === 'nha_trang' ? exploreRows : [{ ...catalogRow, place_id: 'db-da-lat', name: 'Quán Đà Lạt', area_id: 'da_lat', latitude: 11.94, longitude: 108.44 }])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  await waitFor(() => expect(engine.maps).toHaveLength(1))
  const previous = await loadMap()
  fireEvent.click(screen.getByRole('button', { name: 'Nha Trang', exact: true }))
  fireEvent.click(screen.getByText('Da Lat').closest('button')!)
  await waitFor(() => expect(engine.maps).toHaveLength(2))
  const next = await loadMap()
  expect(previous.remove).toHaveBeenCalledOnce()
  await waitFor(() => expect(next.getSource('trip-places')!.data.features.map((feature) => feature.properties.placeId)).toEqual(['db-da-lat']))
  expect(engine.fetchPlaces).toHaveBeenLastCalledWith(['da_lat'], expect.any(AbortSignal))
  expect(screen.getByRole('button', { name: 'View details for Quán Đà Lạt' })).toBeTruthy()
  view.unmount()
  client.clear()
})

it('filters real catalog categories and shares the catalog cache with the trip map', async () => {
  engine.fetchPlaces.mockResolvedValue(exploreRows)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  await waitFor(() => expect(engine.maps).toHaveLength(1))
  const map = await loadMap()
  await screen.findByRole('button', { name: 'View details for Nhà hàng trong catalog' })
  fireEvent.click(screen.getByRole('button', { name: 'Restaurants', exact: true }))
  expect(map.getSource('trip-places')!.data.features.map((feature) => feature.properties.placeId)).toEqual(['db-food'])
  expect(screen.queryByRole('button', { name: 'View details for Hon Chong Promontory' })).toBeNull()
  view.rerender(<QueryClientProvider client={client}><TripMapPanel destination="Nha Trang" /></QueryClientProvider>)
  const tripMap = await loadMap()
  expect(tripMap.getSource('trip-places')!.data.features).toHaveLength(3)
  expect(engine.fetchPlaces).toHaveBeenCalledOnce()
  view.unmount()
  client.clear()
})

it('shows a catalog error and retries without substituting sample Explore places', async () => {
  engine.fetchPlaces.mockRejectedValueOnce(new Error('Không đọc được địa điểm từ database.')).mockResolvedValueOnce(exploreRows)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>{explorePage()}</QueryClientProvider>)
  expect((await screen.findByRole('alert')).textContent).toContain('database')
  expect(screen.queryByRole('button', { name: 'View details for Hon Chong Promontory' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Thử lại' }))
  expect(await screen.findByRole('button', { name: 'View details for Hon Chong Promontory' })).toBeTruthy()
  view.unmount()
  client.clear()
})

it('filters a saved map by its actual days without fetching an unrelated city catalog', async () => {
  const request = vi.spyOn(workspace, 'workspaceRequest').mockResolvedValue({
    places: { [catalogRow.place_id]: catalogRow }, missing_coordinates: [],
    activities: [{ day: 3, place_id: catalogRow.place_id, start_time: '08:30' }],
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  try {
    render(<QueryClientProvider client={client}>
      <SavedTripMap destination="Nha Trang" userId="user" workspace={{ trip_id: 'trip', revision: 1, activities: [] }}/>
    </QueryClientProvider>)
    const day = await screen.findByRole('button', { name: 'Ngày 3' })
    const map = await loadMap()
    fireEvent.click(day)
    expect(map.getSource('trip-places')!.data.features.map((f) => f.properties.placeId)).toEqual([catalogRow.place_id])
    expect(request).toHaveBeenCalledWith('/trips/trip/map', { signal: expect.any(AbortSignal) })
    expect(engine.fetchPlaces).not.toHaveBeenCalled()
    expect(roadRoutes.fetchRoadRoutes).not.toHaveBeenCalled()
    expect(screen.queryByLabelText('Thử lịch trình mẫu theo ngày')).toBeNull()
  } finally {
    request.mockRestore()
    client.clear()
  }
})

it('routes visits in time order, caches identical days, and changes only the route layer on arrival', async () => {
  const a = { ...catalogRow, place_id: 'a', name: 'A' }
  const b = { ...catalogRow, place_id: 'b', name: 'B', longitude: 109.21 }
  const c = { ...catalogRow, place_id: 'c', name: 'C', longitude: 109.22 }
  const activities = [1, 2].flatMap(day => ['c', 'a', 'b'].map((id, i) => ({
    day, id: day + id, name: id, place_id: id, start_time: ['10:00', '08:00', '09:00'][i], end_time: null,
  })))
  vi.spyOn(workspace, 'workspaceRequest').mockResolvedValue({
    places: { a, b, c }, revision: 2, activities, missing_coordinates: [],
  })
  const geometry = { type: 'LineString' as const, coordinates: [[109.205, 12.27], [109.209, 12.28], [109.21, 12.27]] }
  const deferred = Promise.withResolvers<(typeof geometry | null)[]>()
  vi.mocked(roadRoutes.fetchRoadRoutes).mockReturnValueOnce(deferred.promise)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(<QueryClientProvider client={client}>
    <SavedTripMap destination="Nha Trang" userId="user" workspace={{ trip_id: 'trip', revision: 2, activities }}/>
  </QueryClientProvider>)
  const second = await screen.findByRole('button', { name: 'Ngày 2' })
  const map = await loadMap()
  const source = map.getSource('trip-order')!
  expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(
    ['109.205000,12.270000', '109.210000,12.270000', '109.220000,12.270000'], expect.any(AbortSignal))
  expect(source.data.features).toHaveLength(0)
  fireEvent.click(second)
  map.fitBounds.mockClear()
  await act(async () => deferred.resolve([geometry, null]))
  await waitFor(() => expect(source.data.features).toMatchObject([{ geometry, properties: { color: DAY_COLORS[1] } }]))
  expect(screen.getByText(/Chưa có đường đi cho 1 chặng/)).toBeTruthy()
  expect(map.fitBounds).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Tất cả' }))
  expect(source.data.features).toHaveLength(2)
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'A' } })
  expect(source.data.features).toHaveLength(0)
  expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledOnce()
  expect(engine.maps).toHaveLength(1)
})

it('keeps unlocated stops as gaps and never substitutes straight lines after a routing error', async () => {
  const a = { ...catalogRow, place_id: 'a' }
  const b = { ...catalogRow, place_id: 'b', longitude: 109.21 }
  const activities = ['a', 'missing', 'b', 'a'].map((id, i) => ({
    day: 1, id: String(i), name: id, place_id: id, start_time: null, end_time: null,
  }))
  vi.spyOn(workspace, 'workspaceRequest').mockResolvedValue({
    places: { a, b }, revision: 1, activities: activities.filter(item => item.place_id !== 'missing'), missing_coordinates: ['missing'],
  })
  vi.mocked(roadRoutes.fetchRoadRoutes).mockRejectedValueOnce(new Error('Offline'))
  render(<QueryClientProvider client={new QueryClient()}>
    <SavedTripMap destination="Nha Trang" userId="user" workspace={{ trip_id: 'trip', revision: 1, activities }}/>
  </QueryClientProvider>)
  await screen.findByText(/Chưa có đường đi cho 1 chặng/)
  const map = await loadMap()
  expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(['109.210000,12.270000', '109.205000,12.270000'], expect.any(AbortSignal))
  expect(map.getSource('trip-order')!.data.features).toHaveLength(0)
  expect(map.getSource('trip-places')!.data.features).toHaveLength(2)
})

function savedItinerary(ids = ['hotel', 'cafe', 'hotel']): SavedItinerary {
  return {
    place_names: Object.fromEntries(places.map((place) => [place.id, place.name])),
    details: { destination: 'Đà Lạt', travelers: 2, budget_total_vnd: null, interests: [], pace: null,
      transport_modes: ['car'], constraints: [],
      place_coordinates: Object.fromEntries(places.map((place) => [place.id, [place.latitude!, place.longitude!]])) },
    itinerary: { currency: 'VND', summary: { summary_message: 'Saved itinerary', price_status: 'UNKNOWN', total_cost: null },
      routing_estimate: { mode: 'car', total_distance_m: 2000,
        provenance: { method: 'OSRM', source_url: 'https://roads.example', profile: 'driving' } },
      days: [{ day: 1, date: '2026-12-20', activities: ids.map((id, index) => ({
        place_id: id, arrival_time: `${index + 8}:00`, start_time: `${index + 8}:00`, departure_time: `${index + 9}:00`,
        travel_minutes_from_previous: null, price_status: 'UNKNOWN', estimated_total_cost: null,
      })) }, { day: 2, date: '2026-12-21', activities: [] }],
    },
  }
}

it('shows an island pin without adding a road leg to it', async () => {
  const saved = savedItinerary(['cafe'])
  saved.itinerary.map_only_places = [{ place_id: 'island', name: 'Hòn Mun', latitude: 12.1675, longitude: 109.3058 }]
  const client = new QueryClient()
  render(<QueryClientProvider client={client}>
    <SavedItineraryMap {...saved} destination="Nha Trang" />
  </QueryClientProvider>)
  const map = await loadMap()
  expect(map.getSource('trip-places')!.data.features.map(f => f.properties.placeId)).toEqual(['cafe', 'island'])
  expect(roadRoutes.fetchRoadRoutes).not.toHaveBeenCalled()
})

it('keeps an island marker at sea and routes an explicit drop-off to its pier', async () => {
  const saved = savedItinerary(['cafe'])
  saved.itinerary.days[0].end_location_id = 'mun'
  saved.place_names.mun = 'Hòn Mun'
  saved.details!.place_coordinates.mun = [12.1675, 109.3058]
  saved.itinerary.road_access_points = { mun: { latitude: 12.1987645, longitude: 109.2028926, label: 'Bến tàu' } }
  render(<QueryClientProvider client={new QueryClient()}>
    <SavedItineraryMap {...saved} destination="Nha Trang" />
  </QueryClientProvider>)
  const map = await loadMap()
  const markers = map.getSource('trip-places')!.data.features
  expect(markers.find(f => f.properties.placeId === 'mun')?.geometry).toMatchObject({ coordinates: [109.3058, 12.1675] })
  await waitFor(() => expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(
    ['108.100000,16.100000', '109.202893,12.198764'], expect.any(AbortSignal), expect.any(Object)))
})

it('opens the shared interactive map from the saved-trip tab and draws its road geometry with repeated visits', async () => {
  const saved = savedItinerary(['cafe'])
  saved.itinerary.days[0].start_location_id = 'hotel'
  saved.itinerary.days[0].end_location_id = 'hotel'
  saved.itinerary.days[1].start_location_id = '__VIRTUAL_START__'
  saved.itinerary.days[1].end_location_id = '__VIRTUAL_END__'
  const before = JSON.stringify(saved)
  const geometry = { type: 'LineString' as const, coordinates: [[108, 16], [108.04, 16.06], [108.1, 16.1]] }
  vi.mocked(roadRoutes.fetchRoadRoutes).mockResolvedValueOnce([geometry, { ...geometry, coordinates: [...geometry.coordinates].reverse() }])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}><MemoryRouter>
    <TripWorkspace trip={getTripWorkspaceView('trip', 'Saved trip', saved)} savedTrip={{ itinerary: saved }} />
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(screen.getByRole('tab', { name: 'Map' }))
  await screen.findByRole('navigation', { name: 'Lọc ngày tham quan' })
  const map = await loadMap()
  await waitFor(() => expect(map.getSource('trip-order')!.data.features).toHaveLength(2))
  expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(
    ['108.000000,16.000000', '108.100000,16.100000', '108.000000,16.000000'], expect.any(AbortSignal),
    { mode: 'car', source_url: 'https://roads.example', profile: 'driving', network_mode: undefined, exclude: undefined })
  expect(map.getSource('trip-order')!.data.features[0]).toMatchObject({ geometry })
  expect(screen.getByRole('searchbox')).toBeTruthy()
  expect(screen.getByLabelText('Lọc loại địa điểm')).toBeTruthy()
  expect(engine.fetchPlaces).not.toHaveBeenCalled()
  expect(view.container.querySelector('iframe')).toBeNull()
  expect(screen.queryByLabelText('Thử lịch trình mẫu theo ngày')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Ngày 2' }))
  expect(map.getSource('trip-places')!.data.features).toHaveLength(0)
  expect(map.getSource('trip-order')!.data.features).toHaveLength(0)
  expect(JSON.stringify(saved)).toBe(before)
  view.unmount()
  client.clear()
})

it('draws fallback chat itinerary legs by day and labels them as straight-line estimates', async () => {
  const draft = savedItinerary(['hotel', 'cafe'])
  const secondDay = draft.itinerary.days[1]
  secondDay.activities = [...draft.itinerary.days[0].activities].reverse()
  draft.itinerary.routing_estimate = { mode: 'motorbike', total_distance_m: 2000,
    provenance: { method: 'HAVERSINE' }, legs: [
      { day: 1, from_place_id: 'hotel', to_place_id: 'cafe', duration_minutes: 10, distance_m: 1000, method: 'HAVERSINE' },
      { day: 2, from_place_id: 'cafe', to_place_id: 'hotel', duration_minutes: 10, distance_m: 1000, method: 'HAVERSINE' },
    ] }
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <TripWorkspace trip={getTripWorkspaceView('trip', 'Đà Lạt', draft)} draftTrip={{ itinerary: draft }} />
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(screen.getByRole('tab', { name: 'Map' }))
  const dayOne = await screen.findByRole('button', { name: 'Ngày 1' })
  const map = await loadMap()
  const source = map.getSource('trip-order')!
  expect(source.data.features).toMatchObject([
    { geometry: { coordinates: [[108, 16], [108.1, 16.1]] }, properties: { color: DAY_COLORS[0], estimated: true } },
    { geometry: { coordinates: [[108.1, 16.1], [108, 16]] }, properties: { color: DAY_COLORS[1], estimated: true } },
  ])
  expect(screen.getByText(/Nét chấm biểu thị chặng ước tính đường chim bay/)).toBeTruthy()
  expect(screen.queryByText(/Đang tải đường đi/)).toBeNull()
  expect(roadRoutes.fetchRoadRoutes).not.toHaveBeenCalled()
  fireEvent.click(dayOne)
  expect(source.data.features).toMatchObject([{ properties: { color: DAY_COLORS[0] } }])
})

it.each(['HAVERSINE', 'missing'] as const)('opens the shared map for %s routing, retaining saved stops and empty days', async (method) => {
  const saved = savedItinerary(['hotel', 'missing', 'cafe', 'hotel'])
  if (method === 'HAVERSINE') {
    saved.itinerary.routing_estimate = { mode: 'car', total_distance_m: 2000, provenance: { method } }
  } else {
    delete saved.itinerary.routing_estimate
  }
  if (method === 'missing') vi.mocked(roadRoutes.fetchRoadRoutes).mockRejectedValueOnce(new Error('Offline'))
  const before = JSON.stringify(saved)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}><MemoryRouter>
    <TripWorkspace trip={getTripWorkspaceView('trip', 'Saved trip', saved)} savedTrip={{ itinerary: saved }} />
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(screen.getByRole('tab', { name: 'Map' }))
  await screen.findByRole('navigation', { name: 'Lọc ngày tham quan' })
  const map = await loadMap()
  if (method === 'HAVERSINE') {
    expect(roadRoutes.fetchRoadRoutes).not.toHaveBeenCalled()
    expect(map.getSource('trip-order')!.data.features).toMatchObject([
      { geometry: { coordinates: [[108.1, 16.1], [108, 16]] }, properties: { estimated: true } },
    ])
    expect(screen.getByText(/Nét chấm biểu thị chặng ước tính đường chim bay/)).toBeTruthy()
  } else {
    await waitFor(() => expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(
      ['108.100000,16.100000', '108.000000,16.000000'], expect.any(AbortSignal)))
    expect(map.getSource('trip-order')!.data.features).toHaveLength(0)
  }
  expect(map.getSource('trip-places')!.data.features.map(feature => feature.properties.placeId)).toEqual(['hotel', 'cafe'])
  expect(screen.getByRole('searchbox')).toBeTruthy()
  expect(screen.getByLabelText('Lọc loại địa điểm')).toBeTruthy()
  expect(view.container.querySelector('iframe')).toBeNull()
  expect(engine.fetchPlaces).not.toHaveBeenCalled()
  expect(screen.queryByLabelText('Thử lịch trình mẫu theo ngày')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Chọn địa điểm Quán mẫu UI' }))
  expect(await screen.findByRole('heading', { name: 'Quán mẫu UI' })).toBeTruthy()
  expect(map.easeTo).toHaveBeenCalledWith(expect.objectContaining({ center: [108.1, 16.1] }))
  fireEvent.click(screen.getByRole('button', { name: 'Ngày 2' }))
  expect(map.getSource('trip-places')!.data.features).toHaveLength(0)
  expect(JSON.stringify(saved)).toBe(before)
  view.unmount()
  client.clear()
})

it('draws straight estimates per day for an estimated motorbike itinerary without changing the saved itinerary', async () => {
  const saved = savedItinerary()
  saved.itinerary.routing_estimate = { mode: 'motorbike', total_distance_m: 2000, provenance: { method: 'HAVERSINE' } }
  saved.itinerary.days[1].activities = saved.itinerary.days[0].activities.slice(1)
  saved.itinerary.days.push({ day: 3, date: '2026-12-22', activities: [] })
  const before = JSON.stringify(saved)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>
    <SavedItineraryMap {...saved} destination="Đà Lạt" />
  </QueryClientProvider>)
  const map = await loadMap()
  expect(map.getSource('trip-order')!.data.features).toHaveLength(3)
  expect(roadRoutes.fetchRoadRoutes).not.toHaveBeenCalled()
  expect(screen.getByText(/Nét chấm biểu thị chặng ước tính đường chim bay/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Ngày 2' }))
  expect(map.getSource('trip-order')!.data.features).toMatchObject([
    { geometry: { coordinates: [[108.1, 16.1], [108, 16]] }, properties: { color: DAY_COLORS[1], estimated: true } }])
  fireEvent.click(screen.getByRole('button', { name: 'Ngày 3' }))
  expect(map.getSource('trip-order')!.data.features).toHaveLength(0)
  expect(JSON.stringify(saved)).toBe(before)
  view.unmount()
  client.clear()
})

it('preserves missing saved stops and shows no straight connector when road routing fails', async () => {
  vi.mocked(roadRoutes.fetchRoadRoutes).mockRejectedValueOnce(new Error('No route'))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const view = render(<QueryClientProvider client={client}>
    <SavedItineraryMap {...savedItinerary(['hotel', 'missing', 'cafe', 'hotel'])} destination="Đà Lạt" />
  </QueryClientProvider>)
  await screen.findByText(/Chưa có đường đi cho 1 chặng/)
  const map = await loadMap()
  expect(roadRoutes.fetchRoadRoutes).toHaveBeenCalledWith(
    ['108.100000,16.100000', '108.000000,16.000000'], expect.any(AbortSignal), expect.any(Object))
  expect(map.getSource('trip-order')!.data.features).toHaveLength(0)
  expect(map.getSource('trip-places')!.data.features).toHaveLength(2)
  view.unmount()
  client.clear()
})
