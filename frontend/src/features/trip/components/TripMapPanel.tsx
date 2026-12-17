import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { TripMap } from '../../map'
import type { TripMapData } from '../../map'
import { getDestinationAreaIds, getDestinationView } from '../map/destinationViews'
import { workspaceRequest, type Workspace } from '../../itinerary/services/workspaceService'
import { fetchMapPlaces, type CatalogMapRow } from '../../place/services/mapPlaceService'
import { catalogToMapPlace, sampleDaysForCatalog } from '../map/catalogAdapters'
import { useTripRoutes } from '../map/useTripRoutes'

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
  const routes = useTripRoutes(places, days)

  return <div className="space-y-3">
    {data === undefined && areaIds.length > 0 && catalog.isPending && <p role="status" className="text-xs text-slate-500">Đang tải địa điểm đã lưu từ database…</p>}
    {data === undefined && catalog.isError && <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-800"><p>{catalog.error instanceof Error ? catalog.error.message : 'Không tải được địa điểm từ database.'}</p><button className="shrink-0 underline" onClick={() => { void catalog.refetch() }}>Thử lại dữ liệu</button></div>}
    <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs leading-5 text-slate-600">
      <div className="flex flex-wrap items-center justify-between gap-2"><p>{data ? 'Địa điểm của chuyến đi' : 'Địa điểm đã lưu trong database'} · {places.length} địa điểm</p>
        {!data?.days && sample.length > 0 && <label className="flex cursor-pointer items-center gap-2 font-medium"><input type="checkbox" checked={sampleDays} onChange={(event) => setSampleDays(event.target.checked)} />Thử lịch trình mẫu theo ngày</label>}</div>
      {!data?.days && sampleDays && sample.length > 0 && <p className="mt-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900"><b>Lịch trình mẫu kiểm thử.</b> Chỉ cách chia ngày/thứ tự là mẫu, chưa được tối ưu hoặc lưu vào chuyến đi. Thông tin và tọa độ địa điểm vẫn lấy nguyên từ dữ liệu đã cung cấp.</p>}
    </div>
    <TripMap key={destination} destination={destination} initialView={view} places={places} days={days} routes={routes} />
    {data === undefined && !areaIds.length && <p className="text-xs text-slate-500">Chưa ghép được điểm đến này với khu vực trong database. Truyền mapData để hiển thị các địa điểm của chuyến đi.</p>}
  </div>
}

export type TripMapResponse = {
  revision: number
  places: Record<string, CatalogMapRow>
  place_details: Record<string, { rating: number | null; minutes: number | null }>
  activities: { day: number; place_id: string; start_time: string | null }[]
  missing_coordinates: string[]
}

export function SavedTripMap({ destination, workspace, userId }: { destination: string; workspace: Workspace; userId: string }) {
  const { trip_id, revision } = workspace
  const query = useQuery({
    queryKey: ['trip-map', trip_id, userId, revision],
    queryFn: ({ signal }) => workspaceRequest<TripMapResponse>('/trips/' + trip_id + '/map', { signal }),
  })
  const data = useMemo(() => {
    if (!query.data) return
    const places = Object.values(query.data.places).map(catalogToMapPlace)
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
    const days = Array.from(grouped, ([day, placeIds]) => ({ id: String(day), label: 'Ngày ' + day, placeIds }))
    return { places, days }
  }, [query.data, revision, workspace.activities])
  if (query.isError) return <p role="alert">Could not load trip map. <button onClick={() => void query.refetch()}>Retry</button></p>
  if (!data) return <p role="status">Loading map…</p>
  return <>
    {!!query.data?.missing_coordinates.length && <p className="mb-3 text-sm text-slate-500">{query.data.missing_coordinates.length} places without coordinates.</p>}
    {data.places.length ? <TripMapPanel destination={destination} data={data}/> : <p>No places to show on the map yet.</p>}
  </>
}
