import { useMemo } from 'react'
import { useQueries } from '@tanstack/react-query'
import type { LineString } from 'geojson'
import type { MapDay, MapPlace, MapRoutes, MapRouting } from '../../map/types'
import { fetchRoadRoutes, osrmBaseUrl, routeBatches } from './roadRoutes'

export function useTripRoutes(places: readonly MapPlace[], days?: readonly MapDay[], routing?: MapRouting): MapRoutes {
  const requests = useMemo(() => {
    const groups = new Map<string, ReturnType<typeof routeBatches>>()
    for (const batch of routeBatches(places, days ?? [], routing?.roadLegKeys)) {
      const key = batch.stops.join(';')
      const group = groups.get(key) ?? []
      group.push(batch)
      groups.set(key, group)
    }
    return [...groups.values()]
  }, [places, days, routing?.roadLegKeys])

  const results = useQueries({
    queries: requests.map(([{ stops }]) => ({
      queryKey: ['trip-road-route', routing?.source_url ?? osrmBaseUrl, routing?.profile ?? 'driving', routing?.exclude ?? [], stops],
      queryFn: ({ signal }: { signal: AbortSignal }) => routing ? fetchRoadRoutes(stops, signal, routing) : fetchRoadRoutes(stops, signal),
      staleTime: 30 * 60 * 1000,
      gcTime: 30 * 60 * 1000,
      retry: false,
    })),
    combine: (queries) => queries.map((query) => query.data ?? (query.isError ? null : undefined)),
  })

  return useMemo(() => {
    const routes = new Map<string, (LineString | null | undefined)[]>()
    requests.forEach((group, i) => {
      const result = results[i]
      if (result === undefined) return
      for (const { dayId, first, stops } of group) {
        const legs = routes.get(dayId) ?? []
        for (let j = 0; j < stops.length - 1; j++) legs[first + j] = result?.[j] ?? null
        routes.set(dayId, legs)
      }
    })
    return routes
  }, [requests, results])
}
