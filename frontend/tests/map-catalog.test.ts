import { beforeEach, expect, it, vi } from 'vitest'
import { fetchMapAreas, fetchMapPlaces, fetchPlaceDetail, type CatalogMapRow } from '../src/features/place/services/mapPlaceService'
import { catalogToPlace } from '../src/features/place/services/catalogAdapters'
import { catalogToMapPlace, catalogHours, catalogPrice } from '../src/features/trip/map/catalogAdapters'

const api = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('../src/services/api/client', () => ({ apiRequest: api.request }))
beforeEach(() => { api.request.mockReset() })
const row: CatalogMapRow = { place_id: 'db-place', name: 'Địa điểm đã lưu', area_id: 'da_lat', category: null,
  primary_taxonomy: 'scenic_cafe', taxonomy_tags: ['scenic_cafe'], types: ['food'], latitude: 11.94, longitude: 108.44,
  address: 'Địa chỉ DB', rating: 4.5, user_rating_count: 123, source: 'curated_csv',
  photos: [{ url: 'https://example.com/photo.jpg', attributions: ['Tác giả ảnh'] }],
  opening_hours: { timezone: 'Asia/Ho_Chi_Minh', weekly_schedule: [{ weekday: 1, open: '07:00', close: '22:00', is_closed: false }], special_hours: [] },
  opening_hours_verified: false, price: { min: 30000, max: 70000, currency: 'VND', price_status: 'ESTIMATED' } }

it('displays bounded images embedded in the database while rejecting active or malformed data URLs', () => {
  const png = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIW2P4//8/AwAI/AL+KDvKJAAAAABJRU5ErkJggg=='
  expect(catalogToMapPlace({ ...row, photos: [{ url: png }] }).image?.url).toBe(png)
  for (const url of ['data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=', 'data:image/webp;base64,AAAA',
    'data:text/html;base64,PGgxPng8L2gxPg==', 'data:image/png;base64,' + 'A'.repeat(350000)]) {
    expect(catalogToMapPlace({ ...row, photos: [{ url }] }).image).toBeUndefined()
  }
})

it('reads the destination catalog from the backend with abort support and pagination', async () => {
  const page = Array.from({ length: 250 }, (_, index) => ({ ...row, place_id: `db-${index}` }))
  api.request.mockResolvedValueOnce(page).mockResolvedValueOnce([row])
  const signal = new AbortController().signal
  expect(await fetchMapPlaces(['da_lat'], signal)).toHaveLength(251)
  expect(api.request.mock.calls).toEqual([
    ['/api/v1/places?area_id=da_lat&limit=250&offset=0', { signal }],
    ['/api/v1/places?area_id=da_lat&limit=250&offset=250', { signal }],
  ])
})
it('combines several areas in a stable ID order', async () => {
  api.request.mockImplementation(async (path: string) => [{ ...row, place_id: path.includes('hue') ? 'a' : 'b' }])
  const places = await fetchMapPlaces(['da_lat', 'hue'], new AbortController().signal)
  expect(places.map((place) => place.place_id)).toEqual(['a', 'b'])
})
it('lists only catalog area IDs, deduplicates them and supports cancellation', async () => {
  api.request.mockResolvedValue([{ place_id: '1', area_id: 'nha_trang' }, { place_id: '2', area_id: 'da_lat' },
    { place_id: '3', area_id: 'nha_trang' }, { place_id: '4', area_id: null }])
  const signal = new AbortController().signal
  expect(await fetchMapAreas(signal)).toEqual(['da_lat', 'nha_trang'])
  expect(api.request).toHaveBeenCalledWith('/api/v1/places/index', { signal })
})
it('does not query unknown destinations and surfaces an API error instead of substituting fake places', async () => {
  expect(await fetchMapPlaces([], new AbortController().signal)).toEqual([])
  expect(api.request).not.toHaveBeenCalled()
  api.request.mockRejectedValue({ message: 'failure', status: 503 })
  await expect(fetchMapPlaces(['da_nang'], new AbortController().signal)).rejects.toThrow('database')
})
it('distinguishes a missing place from a failed request', async () => {
  api.request.mockRejectedValueOnce({ message: 'Not Found', status: 404 })
  expect(await fetchPlaceDetail('gone', new AbortController().signal)).toBeNull()
  api.request.mockRejectedValueOnce({ message: 'failure', status: 503 })
  await expect(fetchPlaceDetail('db-place', new AbortController().signal)).rejects.toThrow('database')
})
it('preserves database coordinates, rating, attribution, price status and structured hours', () => {
  const place = catalogToMapPlace(row)
  expect(place).toMatchObject({ id: row.place_id, latitude: row.latitude, longitude: row.longitude, category: 'cafe', rating: 4.5, reviewCount: 123 })
  expect(place.image?.attribution).toBe('Tác giả ảnh')
  expect(place.cost).toBe('30.000–70.000 VND (ước tính)')
  expect(place.openingHours).toContain('T2: 07:00–22:00')
  expect(place.openingHours).toContain('Giờ chưa được xác minh')
})
it('does not invent missing fields or call photo endpoints requiring a key', () => {
  expect(catalogToMapPlace({ ...row, price: null, opening_hours: null, rating: null, photos: [{ url: 'https://maps.googleapis.com/maps/api/place/photo?photoreference=test' }] })).toMatchObject({ cost: null, openingHours: null, rating: null, image: undefined })
  expect(catalogPrice({ min: null, max: null, price_status: 'UNKNOWN' })).toBeNull()
  expect(catalogHours({}, false)).toBeNull()
  expect(catalogPrice({ min: 0, max: 0, price_status: 'VERIFIED_FREE' })).toContain('Miễn phí')
  expect(catalogPrice({ min: 0, max: 0, price_status: 'ESTIMATED_FREE' })).toBe('Miễn phí (ước tính)')
})
it('only collapses identical complete weeks and keeps special dates', () => {
  const weekly = Array.from({ length: 7 }, (_, i) => ({ weekday: i + 1, open: '08:00', close: '17:00' }))
  const schedule = { weekly_schedule: weekly, special_hours: [{ date: '2026-12-25', is_closed: true }] }
  expect(catalogHours(schedule, false)).toBe('T2–CN: 08:00–17:00\n2026-12-25: đóng cửa\nGiờ chưa được xác minh')
  weekly[6].close = '12:00'
  expect(catalogHours(schedule, true)).toContain('CN: 08:00–12:00')
})

it('uses the same ID, coordinates, category and metadata for catalog cards and map pins', () => {
  const card = catalogToPlace(row)
  expect(card).toMatchObject({ id: row.place_id, category: 'Cafes', latitude: row.latitude, longitude: row.longitude })
  expect(card.mapPlace).toEqual(catalogToMapPlace(row))
  expect(card.image).toBe(card.mapPlace?.image?.url)
  const missing = catalogToPlace({ ...row, photos: [], rating: null, latitude: null, longitude: null })
  expect(missing).toMatchObject({ image: '', rating: '', latitude: null, longitude: null })
})
