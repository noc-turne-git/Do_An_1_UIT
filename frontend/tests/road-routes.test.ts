import { afterEach, expect, it, vi } from 'vitest'
import { fetchRoadRoutes, itineraryRouting, routeBatches } from '../src/features/trip/map/roadRoutes'

const places = Array.from({ length: 28 }, (_, i) => ({ id: String(i), name: String(i), latitude: 16, longitude: 108 + i / 100 }))
const day = (placeIds: string[]) => ({ id: '1', label: 'Day 1', placeIds })
const stops = ['108,16', '108.01,16', '108.02,16']
const step = (...coordinates: number[][]) => ({ geometry: { type: 'LineString', coordinates } })
const ok = (...legs: unknown[]) => Response.json({ code: 'Ok', routes: [{ legs }] })
const firstLeg = { steps: [
  step([108, 16], [108.005, 16.002]), step([108.005, 16.002], [108.01, 16]), step([108.01, 16], [108.01, 16]),
] }

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

it('uses the dedicated motorcycle graph when configured', () => {
  vi.stubEnv('VITE_OSRM_MOTORBIKE_BASE_URL', 'http://127.0.0.1:5003/')
  try {
    expect(itineraryRouting({ mode: 'motorbike', total_distance_m: 300 })).toMatchObject({
      mode: 'motorbike', network_mode: 'motorbike',
      source_url: 'http://127.0.0.1:5003', profile: 'driving',
    })
  } finally {
    vi.unstubAllEnvs()
  }
})

it('does not draw a car route for a motorcycle when no motorcycle graph is configured', () => {
  vi.stubEnv('VITE_OSRM_MOTORBIKE_BASE_URL', '')
  try {
    const routing = itineraryRouting({ mode: 'motorbike', total_distance_m: 300 })
    expect(routeBatches(places, [day(['0', '1', '2'])], routing?.roadLegKeys)).toEqual([])
  } finally {
    vi.unstubAllEnvs()
  }
})

it('routes both directions through the land access point and keeps the original pin', () => {
  const island = { ...places[1], roadAccess: { latitude: 12.2, longitude: 109.2, label: 'Pier' } }
  const [batch] = routeBatches([places[0], island], [day(['0', '1', '0'])])
  expect(batch.stops).toEqual(['108.000000,16.000000', '109.200000,12.200000', '108.000000,16.000000'])
  expect(island).toMatchObject({ latitude: 16, longitude: 108.01 })
})

it('splits at missing or repeated coordinates, preserving visit indices and a shared waypoint for long routes', () => {
  const batches = routeBatches(places, [day(['0', '1', '1', '0', 'missing', '2', '3'])])
  expect(batches.map(batch => batch.first)).toEqual([0, 2, 5])
  expect(batches[0].stops).toEqual([...batches[1].stops].reverse())
  const long = routeBatches(places, [day(places.map(p => p.id))])
  expect(long.map(batch => batch.stops.length)).toEqual([25, 4])
  expect(long[0].stops.at(-1)).toBe(long[1].stops[0])
  expect(long[1].first).toBe(24)
  expect(routeBatches(places, [day(['0']), day(['1'])])).toEqual([])
})

it('requests geometry for saved road legs only while preserving their source data', () => {
  const saved = {
    mode: 'motorbike', total_distance_m: 300,
    provenance: { method: 'OSRM', profile: 'motorcycle', source_url: 'https://motorbike.example' },
    legs: [
      { day: 1, from_place_id: '0', to_place_id: '1', method: 'OSRM' as const, duration_minutes: 1, distance_m: 100 },
      { day: 1, from_place_id: '1', to_place_id: '2', method: 'HAVERSINE' as const, duration_minutes: 2, distance_m: 200 },
    ],
  }
  const before = JSON.stringify(saved)
  const estimate = itineraryRouting(saved)
  const days = [day(['0', '1', '2', '1', '0'])]
  const island = { ...places[1], roadAccess: { latitude: 12.2, longitude: 109.2, label: 'Pier' } }
  const routed = routeBatches([places[0], island, places[2]], days, estimate?.roadLegKeys)
  expect(routed.map(batch => ({ first: batch.first, stops: batch.stops }))).toEqual([
    { first: 0, stops: ['108.000000,16.000000', '109.200000,12.200000'] },
  ])
  expect(island).toMatchObject({ latitude: 16, longitude: 108.01 })
  expect(estimate?.source_url).toBe('https://motorbike.example')
  expect(estimate?.straightLegKeys).toEqual(new Set([JSON.stringify(['1', '1', '2'])]))
  expect(estimate).toMatchObject({ source_url: 'https://motorbike.example', profile: 'motorcycle' })
  expect(JSON.stringify(saved)).toBe(before)
})

it.each(['car', 'motorbike', 'walking', 'bicycle'] as const)('keeps an estimated %s itinerary on straight legs without road requests', (mode) => {
  const estimate = itineraryRouting({
    mode, total_distance_m: 300, provenance: { method: 'HAVERSINE' },
  })
  expect(estimate?.straightLegKeys).toBe('all')
  expect(routeBatches(places, [day(['0', '1', '2'])], estimate?.roadLegKeys)).toEqual([])
})

it('does not substitute car routes for public transport', () => {
  const fallback = itineraryRouting({ mode: 'public_transport', total_distance_m: 300, provenance: { method: 'HAVERSINE' } })
  expect(routeBatches(places, [day(['0', '1', '2'])], fallback?.roadLegKeys)).toEqual([])
})

it('joins OSRM steps by leg, deduplicates turn points and rejects disconnected step geometry', async () => {
  const fetchMock = vi.fn().mockResolvedValue(ok(firstLeg, { steps: [
    step([108.01, 16], [108.011, 16]), step([108.019, 16], [108.02, 16]),
  ] }))
  vi.stubGlobal('fetch', fetchMock)
  const routes = await fetchRoadRoutes(stops, new AbortController().signal)
  expect(routes).toEqual([{ type: 'LineString', coordinates: [[108, 16], [108.005, 16.002], [108.01, 16]] }, null])
  expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('/route/v1/driving/108,16;108.01,16;108.02,16?steps=true'),
    expect.objectContaining({ credentials: 'omit', referrerPolicy: 'origin' }))
})

it('retains reachable legs around inaccessible stops and throttles follow-up requests', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(Date.now() + 5000)
  const noRoute = () => Response.json({ code: 'NoRoute' }, { status: 400 })
  const fetchMock = vi.fn().mockResolvedValueOnce(noRoute()).mockResolvedValueOnce(ok(firstLeg)).mockResolvedValueOnce(noRoute())
  vi.stubGlobal('fetch', fetchMock)
  const result = fetchRoadRoutes(stops, new AbortController().signal)
  await vi.advanceTimersByTimeAsync(999)
  expect(fetchMock).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(3200)
  const legs = await result
  expect(legs[0]?.coordinates).toHaveLength(3)
  expect(legs[1]).toBeNull()
  expect(fetchMock).toHaveBeenCalledTimes(3)
})

it('never sends cancelled requests', async () => {
  const fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  const controller = new AbortController()
  const request = fetchRoadRoutes(stops, controller.signal)
  controller.abort()
  await expect(request).rejects.toMatchObject({ name: 'AbortError' })
  expect(fetchMock).not.toHaveBeenCalled()
})

it('uses the itinerary routing server and exclusions for every leg, including split retries', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(Date.now() + 5000)
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ code: 'NoRoute' }, { status: 400 }))
    .mockResolvedValueOnce(ok(firstLeg)).mockResolvedValueOnce(ok(firstLeg))
  vi.stubGlobal('fetch', fetchMock)
  const result = fetchRoadRoutes(stops, new AbortController().signal,
    { source_url: 'https://roads.example/', profile: 'motorcycle', mode: 'motorbike', exclude: ['motorway'] })
  await vi.runAllTimersAsync()
  await result
  for (const [url] of fetchMock.mock.calls) {
    expect(url).toContain('https://roads.example/route/v1/motorcycle/')
    expect(url).toContain('continue_straight=false')
    expect(url).toContain('exclude=motorway')
  }
  expect(fetchMock).toHaveBeenCalledTimes(3)
})
