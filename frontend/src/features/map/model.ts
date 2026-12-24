import type { FeatureCollection, LineString, Point } from 'geojson'
import type { MapDay, MapPlace, MapPlaceCategory, MapRoutes, TripMapProps } from './types'

export const DAY_COLORS = ['#c53536', '#a855d0', '#db6b27', '#2563eb', '#087f8c', '#518223']
export const dayColor = (index: number) => DAY_COLORS[index] ?? `hsl(${(index * 137.508) % 360}, 65%, 38%)`
export const legKey = (day: string, from: string, to: string) => JSON.stringify([day, from, to])
export const CATEGORY_META: Record<MapPlaceCategory, { label: string; icon: string; color: string }> = {
  restaurant: { label: 'Nhà hàng', icon: '🍴', color: '#db6b27' },
  cafe: { label: 'Quán cà phê', icon: '☕', color: '#a16207' },
  hotel: { label: 'Khách sạn', icon: '🛏', color: '#7552b9' },
  attraction: { label: 'Tham quan', icon: '◆', color: '#087f8c' },
  other: { label: 'Địa điểm', icon: '●', color: '#526477' },
}
export function hasCoordinates(place: Pick<MapPlace, 'latitude' | 'longitude'>): boolean {
  return typeof place.latitude === 'number' && Number.isFinite(place.latitude) && Math.abs(place.latitude) <= 90
    && typeof place.longitude === 'number' && Number.isFinite(place.longitude) && Math.abs(place.longitude) <= 180
}
export function categoryFromTypes(types: readonly string[]): MapPlaceCategory {
  if (types.some((type) => ['cafe', 'scenic_cafe', 'coffee_shop'].includes(type))) return 'cafe'
  if (types.some((type) => ['hotel', 'lodging'].includes(type))) return 'hotel'
  if (types.some((type) => ['restaurant', 'food', 'local_food', 'seafood_dining', 'street_food'].includes(type))) return 'restaurant'
  return types.length ? 'attraction' : 'other'
}
export function normalizeMapSearch(value: string): string {
  return value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase().trim()
}

export function indexMapPlaces(places: readonly MapPlace[]) {
  const byId = new Map<string, MapPlace>()
  for (const place of places) {
    if (typeof place.id === 'string' && place.id.trim() && !byId.has(place.id) && hasCoordinates(place)) byId.set(place.id, place)
  }
  return byId
}

export function dayLegs(day: MapDay, byId: ReadonlyMap<string, MapPlace>) {
  // Check adjacent visits before filtering. Missing stops must break a route.
  return day.placeIds.flatMap((id, index) => {
    const from = byId.get(id), to = byId.get(day.placeIds[index + 1])
    if (!from || !to || (from.latitude === to.latitude && from.longitude === to.longitude)) return []
    return [{ index, from, to }]
  })
}

export function buildMapModel(places: readonly MapPlace[], days: readonly MapDay[], activeDay: string | null,
  filters: { query?: string; category?: MapPlaceCategory | 'all' } = {}) {
  const byId = indexMapPlaces(places)
  const valid = [...byId.values()]
  const visibleDays = days.map((day, index) => ({ ...day, color: dayColor(index) }))
    .filter((day) => activeDay === null || day.id === activeDay)
  const query = normalizeMapSearch(filters.query ?? '')
  // One list row per place in first-visit order. Badges retain every visit.
  const ordered = activeDay === null ? valid : [...new Set(visibleDays.flatMap((day) => day.placeIds))]
    .map((id) => byId.get(id)).filter((place): place is MapPlace => place !== undefined)
  const visible = ordered.filter((place) => (!query || normalizeMapSearch(place.name).includes(query))
    && (!filters.category || filters.category === 'all' || (place.category ?? 'other') === filters.category))
  const visibleIds = new Set(visible.map((place) => place.id))
  const points: FeatureCollection<Point> = { type: 'FeatureCollection', features: visible.map((place) => ({
    type: 'Feature', geometry: { type: 'Point', coordinates: [place.longitude!, place.latitude!] }, properties: { placeId: place.id, name: place.name },
  })) }
  const legs = visibleDays.flatMap((day) => dayLegs(day, byId)
    .filter(({ from, to }) => visibleIds.has(from.id) && visibleIds.has(to.id))
    .map(({ index, from, to }) => ({ dayId: day.id, index, from, to, color: day.color })))
  const visits = (id: string) => visibleDays.flatMap((day) => day.placeIds.flatMap((placeId, index) =>
    placeId === id ? [{ label: day.label, order: index + 1, color: day.color }] : []))
  const unknownStops = days.reduce((count, day) => count + day.placeIds.filter((id) => !byId.has(id)).length, 0)
  return { visible, visibleIds, valid, byId, points, legs, visits, omitted: places.length - valid.length, unknownStops }
}

export function buildRouteLines(legs: ReturnType<typeof buildMapModel>['legs'], routes?: MapRoutes, provenance?: TripMapProps['legProvenance']) {
  const lines: FeatureCollection<LineString> = { type: 'FeatureCollection', features: [] }
  const { roadLegKeys, straightLegKeys } = provenance ?? {}
  let pending = 0, unavailable = 0, estimated = 0
  for (const { dayId, index, from, to, color } of legs) {
    const key = legKey(dayId, from.id, to.id)
    const geometry = routes?.get(dayId)?.[index]
    if (geometry) {
      lines.features.push({ type: 'Feature', properties: { color }, geometry })
    } else if (straightLegKeys === 'all' || straightLegKeys?.has(key)) {
      const start = from.roadAccess ?? from
      const end = to.roadAccess ?? to
      if (start.longitude === end.longitude && start.latitude === end.latitude) continue
      lines.features.push({ type: 'Feature', properties: { color, estimated: true }, geometry: {
        type: 'LineString', coordinates: [[start.longitude!, start.latitude!], [end.longitude!, end.latitude!]],
      } })
      estimated++
    } else if (routes && geometry === undefined && (!roadLegKeys || roadLegKeys.has(key))) pending++
    else unavailable++
  }
  return { lines, pending, unavailable, estimated }
}
