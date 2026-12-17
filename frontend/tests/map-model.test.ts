import { describe, expect, it } from 'vitest'
import { buildMapModel, buildRouteLines, hasCoordinates, categoryFromTypes } from '../src/features/map/model'
import { toMapDays, toMapPlace } from '../src/features/map/adapters'
import type { MapPlace } from '../src/features/map/types'
import { getDestinationAreaIds, getDestinationView } from '../src/features/trip/map/destinationViews'
import { sampleDaysForCatalog } from '../src/features/trip/map/catalogAdapters'

const a: MapPlace = { id: 'a', name: 'A', latitude: 16, longitude: 108 }
const b: MapPlace = { id: 'b', name: 'B', latitude: 17, longitude: 109 }
const days = [{ id: '1', label: 'First', placeIds: ['b', 'a'] }, { id: '2', label: 'Second', placeIds: ['a'] }]

describe('map input and geometry', () => {
  it('rejects missing, string, non-finite and out-of-range coordinates; accepts zero', () => {
    for (const latitude of [null, undefined, NaN, Infinity, 91, -91, '16']) expect(hasCoordinates({ ...a, latitude } as MapPlace)).toBe(false)
    for (const longitude of [181, -181, NaN, null]) expect(hasCoordinates({ ...a, longitude })).toBe(false)
    expect(hasCoordinates({ ...a, latitude: 0, longitude: 0 })).toBe(true)
  })
  it('works without itinerary, deduplicates and counts invalid records', () => {
    const model = buildMapModel([a, b, a, { id: 'missing', name: 'Missing' }], [], null)
    expect(model.visible).toEqual([a, b])
    expect(model.omitted).toBe(2)
    expect(model.legs).toHaveLength(0)
    expect(model.points.features[0].geometry.coordinates).toEqual([108, 16])
  })
  it('preserves day colors, visit order and repeated visits across days', () => {
    const all = buildMapModel([a, b], days, null)
    expect(all.visits('a').map((visit) => visit.order)).toEqual([2, 1])
    const geometry = { type: 'LineString' as const, coordinates: [[109, 17], [108.8, 16.3], [108, 16]] }
    const routes = new Map([['1', [geometry]]])
    expect(buildRouteLines(all.legs, routes).lines.features[0]).toMatchObject({
      geometry, properties: { color: all.visits('a')[0].color },
    })
    expect(buildRouteLines(all.legs, new Map())).toMatchObject({ pending: 1, lines: { features: [] } })
    expect(buildRouteLines(all.legs, new Map([['1', [null]]]))).toMatchObject({ unavailable: 1, lines: { features: [] } })
    expect(buildMapModel([a, b], days, '1').visible).toEqual([b, a])
    expect(buildMapModel([a, b], days, '1', { query: 'A' }).visits('a')[0].order).toBe(2)
    const second = buildMapModel([a, b], days, '2')
    expect(buildRouteLines(second.legs, routes).lines.features).toHaveLength(0)
    expect(second.visible).toEqual([a])
    expect(second.visits('a')[0].color).toBe(all.visits('a')[1].color)
  })
  it('breaks lines at missing stops and reports references without coordinates', () => {
    const model = buildMapModel([a, b], [{ id: '1', label: 'One', placeIds: ['a', 'missing', 'b'] }], null)
    expect(model.legs).toHaveLength(0)
    expect(model.unknownStops).toBe(1)
    expect(model.visits('b')[0].order).toBe(3)
  })
  it('adapts nested Place Agent and flat PlanningPlace coordinates without inference', () => {
    expect(toMapPlace({ place_id: 'a', name: 'Cafe', location: { latitude: 16, longitude: 108, address: 'Address' }, types: ['cafe'] })).toMatchObject({ id: 'a', latitude: 16, longitude: 108, category: 'cafe', address: 'Address' })
    expect(toMapPlace({ place_id: 'a', name: 'Hotel', latitude: 16, longitude: 108, types: ['lodging'] }).category).toBe('hotel')
    expect(toMapPlace({ place_id: 'a', name: 'Missing' }).latitude).toBeUndefined()
    expect(toMapDays({ days: [{ day: 2, date: '2026-12-16', activities: [{ place_id: 'b' }, { place_id: 'a' }] }] })[0].placeIds).toEqual(['b', 'a'])
    expect(categoryFromTypes(['food'])).toBe('restaurant')
  })
  it('frames Vietnamese destinations and only makes sample days from supplied place IDs', () => {
    expect(getDestinationView('Đà Nẵng')!.center).toEqual([108.222, 16.067])
    expect(getDestinationView('Da Lat, Vietnam')!.center).toEqual([108.442, 11.942])
    expect(getDestinationAreaIds('Đà Lạt, Việt Nam')).toEqual(['da_lat'])
    expect(getDestinationAreaIds('da_nang')).toEqual(['da_nang'])
    expect(getDestinationAreaIds('Đà Lạt và Đà Nẵng')).toEqual(['da_lat', 'da_nang'])
    const sample = sampleDaysForCatalog([a, b, { id: 'invalid', name: 'Missing' }])
    expect(sample[0].placeIds).toEqual(['a', 'b'])
    expect(sample[0].label).toContain('Mẫu')
    expect(getDestinationView('unknown')).toBeUndefined()
    expect(getDestinationView('Huế')!.center).toEqual([107.59, 16.463])
  })
  it('searches Vietnamese names without accents, intersects category/day, and never bridges hidden stops', () => {
    const places: MapPlace[] = [{ ...a, name: 'Nhà hàng Đẹp', category: 'restaurant' }, { ...b, name: 'Cà phê', category: 'cafe' }]
    expect(buildMapModel(places, days, null, { query: ' nha hang dep ' }).visible.map((place) => place.id)).toEqual(['a'])
    const model = buildMapModel(places, days, '1', { category: 'cafe' })
    expect(model.visible.map((place) => place.id)).toEqual(['b'])
    expect(model.visits('b')[0].order).toBe(1)
    expect(model.legs).toHaveLength(0)
    expect(buildMapModel(places, [], null, { query: 'missing' }).visible).toHaveLength(0)
  })
})
