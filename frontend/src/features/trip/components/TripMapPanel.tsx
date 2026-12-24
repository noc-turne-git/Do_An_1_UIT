import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { PlaceDetailsMap as TripMap } from '../../place/components/PlaceDetailsMap'
import type { TripMapData } from '../../map'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { getDestinationAreaIds, getDestinationView } from '../map/destinationViews'
import { workspaceRequest, type Workspace } from '../../itinerary/services/workspaceService'
import { fetchMapPlaces, type CatalogMapRow } from '../../place/services/mapPlaceService'
import { catalogToMapPlace, sampleDaysForCatalog } from '../map/catalogAdapters'
import { useTripRoutes } from '../map/useTripRoutes'
import { itineraryRouting } from '../map/roadRoutes'

/** Database reads belong here; TripMap itself stays independent of data services. */
export function TripMapPanel({ destination, data }: { destination: string; data?: TripMapData }) {
  const [sampleDays, setSampleDays] = useState(false)
  const view = useMemo(() => data?.initialView ?? getDestinationView(destination), [data?.initialView, destination])
  const areaIds = useMemo(() => getDestinationAreaIds(destination), [destination])
  const catalog = useQuery({ queryKey: ['place-catalog', ...areaIds],
    queryFn: ({ signal }) => fetchMapPlaces(areaIds, signal), enabled: data === undefined && areaIds.length > 0,
    staleTime: 5 * 60 * 1000, retry: false })
  const places = useMemo(() => data?.places ?? (catalog.data ?? []).map(catalogToMapPlace), [data?.places, catalog.data])
  const sample = useMemo(() => data?.days ? [] : sampleDaysForCatalog(places), [data?.days, places])
  const days = data?.days ?? (sampleDays ? sample : undefined)
  const routes = useTripRoutes(places, days, data?.routing)

  return <div className="space-y-3">
    {data === undefined && areaIds.length > 0 && catalog.isPending && <p role="status" className="text-xs text-slate-500">Đang tải địa điểm đã lưu từ database…</p>}
    {data === undefined && catalog.isError && <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-800"><p>{catalog.error instanceof Error ? catalog.error.message : 'Không tải được địa điểm từ database.'}</p><button className="shrink-0 underline" onClick={() => { void catalog.refetch() }}>Thử lại dữ liệu</button></div>}
    <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs leading-5 text-slate-600">
      <div className="flex flex-wrap items-center justify-between gap-2"><p>{data ? 'Địa điểm của chuyến đi' : 'Địa điểm đã lưu trong database'} · {places.length} địa điểm</p>
        {!data?.days && sample.length > 0 && <label className="flex cursor-pointer items-center gap-2 font-medium"><input type="checkbox" checked={sampleDays} onChange={(event) => setSampleDays(event.target.checked)} />Thử lịch trình mẫu theo ngày</label>}</div>
      {data?.routing?.notice && <p className="mt-1">{data.routing.notice}</p>}
      {data?.routing?.mode === 'motorbike' && data.routing.network_mode === 'car' && <p className="mt-1">Tuyến tham khảo theo đường ô tô cho chuyến đi xe máy.</p>}
      {!data?.days && sampleDays && sample.length > 0 && <p className="mt-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900"><b>Lịch trình mẫu kiểm thử.</b> Chỉ cách chia ngày/thứ tự là mẫu, chưa được tối ưu hoặc lưu vào chuyến đi. Thông tin và tọa độ địa điểm vẫn lấy nguyên từ dữ liệu đã cung cấp.</p>}
    </div>
    <TripMap key={destination} destination={destination} initialView={view} places={places} days={days} routes={routes} routeMode={data?.routing?.network_mode ?? data?.routing?.mode} />
    {data === undefined && !areaIds.length && <p className="text-xs text-slate-500">Chưa ghép được điểm đến này với khu vực trong database. Truyền mapData để hiển thị các địa điểm của chuyến đi.</p>}
  </div>
}

function islandMarkers(itinerary?: SavedItinerary['itinerary']) {
  return (itinerary?.map_only_places ?? []).map(({ place_id, name, latitude, longitude }) => ({
    id: place_id, name: name + ' (chỉ xem trên bản đồ)', latitude, longitude, category: 'other' as const,
  }))
}

export function SavedItineraryMap({ destination, ...saved }: SavedItinerary & { destination: string }) {
  const { itinerary, place_names: names, details } = saved
  const data = useMemo<TripMapData>(() => {
    const activities = itinerary.days.flatMap((day) => day.activities)
    const days = itinerary.days.map((day) => {
      const placeIds = day.activities.map((activity) => activity.place_id)
      const endpoint = (id?: string | null) => id && !['__VIRTUAL_START__', '__VIRTUAL_END__'].includes(id)
      if (endpoint(day.start_location_id) && day.start_location_id !== placeIds[0]) placeIds.unshift(day.start_location_id!)
      if (endpoint(day.end_location_id) && day.end_location_id !== placeIds.at(-1)) placeIds.push(day.end_location_id!)
      return { id: String(day.day), label: 'Ngày ' + day.day, placeIds }
    })
    const ids = [...new Set(days.flatMap((day) => day.placeIds))]
    return {
      places: [...ids.map((id) => {
        const point = details?.place_coordinates?.[id]
        const visits = activities.filter((activity) => activity.place_id === id)
        const category: TripMapData['places'][number]['category'] = visits.some((activity) => ['check_in', 'check_out', 'hotel_breakfast'].includes(activity.kind ?? ''))
          ? 'hotel' : visits.some((activity) => activity.kind === 'meal') ? 'restaurant' : 'other'
        const roadAccess = itinerary.road_access_points?.[id]
        return { id, name: names[id] ?? id, latitude: point?.[0], longitude: point?.[1], category,
          roadAccess, address: roadAccess?.label }
      }), ...islandMarkers(itinerary)],
      // Keep repeated visits, unlocated stops and empty days from the saved itinerary.
      days,
      routing: itineraryRouting(itinerary.routing_estimate),
    }
  }, [itinerary, names, details?.place_coordinates])
  return <TripMapPanel destination={destination} data={data} />
}

export type TripMapResponse = {
  revision: number
  places: Record<string, CatalogMapRow>
  place_details: Record<string, { rating: number | null; minutes: number | null }>
  activities: { day: number; place_id: string; start_time: string | null }[]
  missing_coordinates: string[]
}

export function SavedTripMap({ destination, workspace, userId, saved }: { destination: string; workspace: Workspace; userId: string; saved?: SavedItinerary | null }) {
  const { trip_id, revision } = workspace
  const query = useQuery({
    queryKey: ['trip-map', trip_id, userId, revision],
    queryFn: ({ signal }) => workspaceRequest<TripMapResponse>('/trips/' + trip_id + '/map', { signal }),
  })
  const data = useMemo(() => {
    if (!query.data) return
    const places = Object.values(query.data.places).map(catalogToMapPlace).map(place => {
      const roadAccess = saved?.itinerary.road_access_points?.[place.id]
      return roadAccess ? { ...place, roadAccess, address: roadAccess.label } : place
    })
    for (const marker of islandMarkers(saved?.itinerary)) {
      if (!places.some((place) => place.id === marker.id)) places.push(marker)
    }
    const grouped = new Map<number, string[]>()
    // /map omits unlocated stops. Preserve those gaps from the matching workspace.
    const activities = query.data.revision === revision ? workspace.activities : query.data.activities
    for (const activity of [...activities].sort((a, b) =>
      a.day - b.day || (a.start_time ?? '').localeCompare(b.start_time ?? ''))) {
      if (!activity.place_id) continue
      const ids = grouped.get(activity.day) ?? []
      ids.push(activity.place_id)
      grouped.set(activity.day, ids)
    }
    // Workspace activities omit pickup/drop-off stops. Only restore the
    // original access endpoints while the visit order still matches.
    for (const day of saved?.itinerary.days ?? []) {
      const ids = grouped.get(day.day)
      if (!ids || ids.length !== day.activities.length || !ids.every((id, i) => id === day.activities[i].place_id)) continue
      for (const [id, start] of [[day.start_location_id, true], [day.end_location_id, false]] as const) {
        if (!id || !saved) continue
        const roadAccess = saved.itinerary.road_access_points?.[id]
        const pin = saved.details?.place_coordinates[id]
        if (!roadAccess || !pin) continue
        if (!places.some(place => place.id === id)) {
          places.push({ id, name: saved.place_names[id] ?? id, latitude: pin[0], longitude: pin[1],
            category: 'other', roadAccess, address: roadAccess.label })
        }
        if (start && ids[0] !== id) ids.unshift(id)
        if (!start && ids[ids.length - 1] !== id) ids.push(id)
      }
    }
    const days = Array.from(grouped, ([day, placeIds]) => ({ id: String(day), label: 'Ngày ' + day, placeIds }))
    return { places, days, routing: itineraryRouting(saved?.itinerary.routing_estimate, false) }
  }, [query.data, revision, workspace.activities, saved])
  if (query.isError) return <p role="alert">Could not load trip map. <button onClick={() => void query.refetch()}>Retry</button></p>
  if (!data) return <p role="status">Loading map…</p>
  return <>
    {!!query.data?.missing_coordinates.length && <p className="mb-3 text-sm text-slate-500">{query.data.missing_coordinates.length} places without coordinates.</p>}
    {data.places.length ? <TripMapPanel destination={destination} data={data}/> : <p>No places to show on the map yet.</p>}
  </>
}
