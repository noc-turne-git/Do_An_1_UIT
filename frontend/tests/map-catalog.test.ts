import { beforeEach, expect, it, vi } from 'vitest'
import { fetchMapAreas, fetchMapPlaces, fetchPlaceDetail, fetchPlaceIndex, type CatalogMapRow } from '../src/features/place/services/mapPlaceService'
import { catalogToPlace } from '../src/features/place/services/catalogAdapters'
import { catalogToMapPlace, catalogHours, catalogPrice } from '../src/features/trip/map/catalogAdapters'

const api = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('../src/services/api/client', () => ({ apiRequest: api.request }))
vi.mock('../src/lib/supabase', () => ({ requireSupabase: () => { throw new Error('Catalog must use the selected backend') } }))
beforeEach(() => {
  api.request.mockReset()
})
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
    ['/api/v1/place-catalog?projection=map&limit=250&offset=0&area_id=da_lat', { signal }],
    ['/api/v1/place-catalog?projection=map&limit=250&offset=250&area_id=da_lat', { signal }],
  ])
})
it('lists only catalog area IDs, deduplicates them and supports cancellation', async () => {
  api.request.mockResolvedValue([
    { place_id: '1', area_id: 'nha_trang' }, { place_id: '2', area_id: 'da_lat' },
    { place_id: '3', area_id: 'nha_trang' }, { place_id: '4', area_id: null },
  ])
  const signal = new AbortController().signal
  expect(await fetchMapAreas(signal)).toEqual(['da_lat', 'nha_trang'])
  expect(api.request).toHaveBeenCalledWith('/api/v1/place-catalog?projection=areas&limit=250&offset=0', { signal })
})
it('does not query unknown destinations and surfaces an API error instead of substituting fake places', async () => {
  expect(await fetchMapPlaces([], new AbortController().signal)).toEqual([])
  expect(api.request).not.toHaveBeenCalled()
  api.request.mockRejectedValueOnce({ message: 'failure', status: 503 })
  await expect(fetchMapPlaces(['da_nang'], new AbortController().signal)).rejects.toThrow('Không đọc được địa điểm từ database')
})

it('uses lightweight backend projections for search and preserves multiple destination filters', async () => {
  const signal = new AbortController().signal
  api.request.mockResolvedValue([])
  await fetchPlaceIndex(signal)
  expect(api.request).toHaveBeenLastCalledWith('/api/v1/place-catalog?projection=index&limit=250&offset=0', { signal })
  await fetchMapPlaces(['da_nang', 'hoi_an'], signal)
  expect(api.request).toHaveBeenLastCalledWith('/api/v1/place-catalog?projection=map&limit=250&offset=0&area_id=da_nang&area_id=hoi_an', { signal })
})

it('loads details from the same backend, encodes IDs and treats only 404 as missing', async () => {
  const signal = new AbortController().signal
  api.request.mockResolvedValueOnce({ ...row, description: 'Detail' })
  expect(await fetchPlaceDetail('place/a', signal)).toMatchObject({ description: 'Detail' })
  expect(api.request).toHaveBeenLastCalledWith('/api/v1/places/place%2Fa', { signal })
  api.request.mockRejectedValueOnce({ status: 404 }).mockRejectedValueOnce({ status: 500 })
  expect(await fetchPlaceDetail('missing', signal)).toBeNull()
  await expect(fetchPlaceDetail('broken', signal)).rejects.toMatchObject({ status: 500 })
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
