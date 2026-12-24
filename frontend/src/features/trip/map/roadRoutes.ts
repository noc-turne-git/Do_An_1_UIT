import type { LineString, Position } from 'geojson'
import { dayLegs, hasCoordinates, indexMapPlaces } from '../../map/model'
import type { MapDay, MapPlace, MapRouting } from '../../map/types'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'

export const osrmBaseUrl = (import.meta.env.VITE_OSRM_BASE_URL || 'https://router.project-osrm.org').replace(/\/+$/, '')
const MAX_STOPS = 25
const SNAP_RADIUS_METERS = 500

const legKey = (day: string, from: string, to: string) => JSON.stringify([day, from, to])

export function itineraryRouting(estimate?: SavedItinerary['itinerary']['routing_estimate'], savedLegs = true): MapRouting | undefined {
  const provenance = estimate?.provenance
  const mode = estimate?.mode
  const roadMode = !!mode && ['car', 'motorbike', 'walking', 'bicycle'].includes(mode)
  const estimated = provenance?.method === 'HAVERSINE' || estimate?.legs?.some((leg) => leg.method === 'HAVERSINE')
  const display = estimated && roadMode ? {
    notice: 'Tuyến đường được tra thêm để hiển thị. Thời gian và khoảng cách trong lịch vẫn là ước tính đã lưu.',
  } : {}
  if (estimate && provenance?.method === 'OSRM' && provenance.source_url && provenance.profile) {
    return { mode: estimate.mode, source_url: provenance.source_url, profile: provenance.profile,
      network_mode: provenance.network_mode, exclude: provenance.exclude, ...display,
      roadLegKeys: savedLegs && estimate.legs ? new Set(estimate.legs.filter((leg) =>
        leg.method === 'OSRM' || (roadMode && leg.method === 'HAVERSINE'))
        .map((leg) => legKey(String(leg.day), leg.from_place_id, leg.to_place_id))) : undefined }
  }
  if (mode && !roadMode && provenance?.method === 'HAVERSINE') {
    return { mode, source_url: osrmBaseUrl, profile: 'driving', roadLegKeys: new Set() }
  }
  if (mode === 'walking' || mode === 'bicycle') {
    return { mode, profile: 'driving', ...display, source_url: mode === 'walking'
      ? 'https://routing.openstreetmap.de/routed-foot' : 'https://routing.openstreetmap.de/routed-bike' }
  }
  if (mode === 'motorbike') return { mode, network_mode: 'car', profile: 'driving', source_url: osrmBaseUrl, ...display }
  if (mode === 'car' && provenance?.method === 'HAVERSINE') {
    return { mode, profile: 'driving', source_url: osrmBaseUrl, ...display }
  }
}

type Batch = { dayId: string; first: number; stops: string[] }

function coordinate(place: MapPlace) {
  return `${place.longitude!.toFixed(6)},${place.latitude!.toFixed(6)}`
}

export function routeBatches(places: readonly MapPlace[], days: readonly MapDay[], roadLegKeys?: ReadonlySet<string>) {
  // Route a copy so markers and the original geographic bounds stay intact.
  const byId = indexMapPlaces(places.map(place => place.roadAccess && hasCoordinates(place)
    ? { ...place, latitude: place.roadAccess.latitude, longitude: place.roadAccess.longitude }
    : place))
  const batches: Batch[] = []
  for (const day of days) {
    let batch: Batch | undefined
    for (const { index, from, to } of dayLegs(day, byId)) {
      if (roadLegKeys && !roadLegKeys.has(legKey(day.id, from.id, to.id))) continue
      // The Table evaluates each directed pair independently; use the same boundaries.
      if (roadLegKeys || !batch || batch.stops.length >= MAX_STOPS || index !== batch.first + batch.stops.length - 1) {
        batch = { dayId: day.id, first: index, stops: [coordinate(from)] }
        batches.push(batch)
      }
      batch.stops.push(coordinate(to))
    }
  }
  return batches
}

// Limit request starts across all days and skip queued work after leaving the map.
let queue = Promise.resolve()
let nextStart = 0
function waitForSlot(signal: AbortSignal) {
  const slot = queue.then(async () => {
    signal.throwIfAborted()
    const delay = nextStart - Date.now()
    if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay))
    signal.throwIfAborted()
    nextStart = Date.now() + 1050
  })
  queue = slot.catch(() => {})
  return slot
}

type RouteLeg = { steps?: { geometry?: LineString }[] }

function legGeometry(leg: RouteLeg): LineString | null {
  if (!Array.isArray(leg?.steps)) return null
  const coordinates: Position[] = []
  for (const step of leg.steps) {
    const geometry = step?.geometry
    if (geometry?.type !== 'LineString' || !Array.isArray(geometry.coordinates) || !geometry.coordinates.length) return null
    for (const [index, point] of geometry.coordinates.entries()) {
      if (!Array.isArray(point) || !hasCoordinates({ longitude: point[0], latitude: point[1] })) return null
      const previous = coordinates.at(-1)
      if (previous && previous[0] === point[0] && previous[1] === point[1]) continue
      // Never draw a straight connector between disconnected provider steps.
      if (previous && index === 0) return null
      coordinates.push(point)
    }
  }
  return coordinates.length >= 2 ? { type: 'LineString', coordinates } : null
}

export async function fetchRoadRoutes(stops: string[], signal: AbortSignal, routing?: MapRouting): Promise<(LineString | null)[]> {
  await waitForSlot(signal)
  const radiuses = stops.map(() => SNAP_RADIUS_METERS).join(';')
  const baseUrl = (routing?.source_url ?? osrmBaseUrl).replace(/\/+$/, '')
  const profile = encodeURIComponent(routing?.profile ?? 'driving')
  const exclude = routing?.exclude?.length ? `&exclude=${encodeURIComponent(routing.exclude.join(','))}` : ''
  const response = await fetch(`${baseUrl}/route/v1/${profile}/${stops.join(';')}?steps=true&overview=false&geometries=geojson&radiuses=${radiuses}&continue_straight=false${exclude}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(12000)]), credentials: 'omit', referrerPolicy: 'origin',
  })
  if (!response.ok && response.status !== 400) throw new Error(`OSRM HTTP ${response.status}`)
  const body = await response.json()
  if (body.code === 'NoRoute' || body.code === 'NoSegment') {
    // Isolate an unreachable stop without discarding the rest of the day.
    if (stops.length === 2) return [null]
    const split = Math.floor(stops.length / 2)
    const left = await fetchRoadRoutes(stops.slice(0, split + 1), signal, routing)
    const right = await fetchRoadRoutes(stops.slice(split), signal, routing)
    return [...left, ...right]
  }
  const legs: RouteLeg[] = body.routes?.[0]?.legs
  if (!response.ok || body.code !== 'Ok' || !Array.isArray(legs) || legs.length !== stops.length - 1) {
    throw new Error('Invalid OSRM route')
  }
  return legs.map(legGeometry)
}
