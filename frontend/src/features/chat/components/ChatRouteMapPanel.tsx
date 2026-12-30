import { useMemo, useState } from 'react'
import type { LineString } from 'geojson'
import { ArrowLeft } from 'lucide-react'
import { TripMap } from '../../map/components/TripMap'
import { legKey } from '../../map/model'
import type { MapRoutes } from '../../map/types'
import type { RouteResult } from '../services/chatApi'

const labels: Record<string, string> = { car: 'Ô tô', motorbike: 'Xe máy', bicycle: 'Xe đạp', walking: 'Đi bộ' }
const km = (meters: number) => `${(meters / 1000).toLocaleString('vi-VN', { maximumFractionDigits: 1 })} km`
const minutes = (value: number) => value >= 60 ? `${Math.floor(value / 60)} giờ ${value % 60} phút` : `${value} phút`

export function ChatRouteMapPanel({ result, onBack }: { result: RouteResult; onBack?: () => void }) {
  const [mode, setMode] = useState(result.options[0]?.mode ?? 'car')
  const option = result.options.find((item) => item.mode === mode) ?? result.options[0]
  const places = useMemo(() => result.stops.map((stop) => ({ id: stop.place_id, name: stop.name,
    latitude: stop.latitude, longitude: stop.longitude })), [result.stops])
  const routes = useMemo<MapRoutes>(() => new Map([['route', (option?.legs ?? []).map((leg) =>
    leg.geometry ? { type: 'LineString', coordinates: leg.geometry } as LineString : null)]]), [option])
  const legProvenance = useMemo(() => ({ straightLegKeys: new Set((option?.legs ?? [])
    .filter((leg) => leg.method === 'HAVERSINE')
    .map((leg) => legKey('route', leg.from_place_id, leg.to_place_id))) }), [option])
  const day = useMemo(() => [{ id: 'route', label: 'Tuyến yêu cầu', placeIds: result.stops.map((stop) => stop.place_id) }], [result.stops])
  if (!option) return null
  return <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-3 rounded-tl-[22px] border-l border-slate-200 bg-white p-4">
    {onBack && <button type="button" onClick={onBack}
      className="inline-flex items-center gap-2 self-start rounded-full border border-slate-200 px-4 py-2 text-sm">
      <ArrowLeft size={16} aria-hidden="true" /> Back to itinerary</button>}
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="text-lg font-semibold">Ước tính tuyến đường</h2>
        <p className="text-sm text-slate-600">{labels[option.mode]} · {option.estimated ? 'Có chặng ước tính' : 'Theo đường bộ'}</p></div>
      {result.options.length > 1 && <label className="text-sm">Phương tiện{' '}
        <select aria-label="Phương tiện định tuyến" value={mode} onChange={(event) => setMode(event.target.value as typeof mode)}
          className="rounded-lg border border-slate-300 px-2 py-1">{result.options.map((item) =>
            <option key={item.mode} value={item.mode}>{labels[item.mode]}</option>)}</select></label>}
    </div>
    <div className="grid grid-cols-2 gap-2 text-sm">
      <div className="rounded-lg bg-slate-50 p-3"><span className="text-slate-500">Toàn hành trình</span>
        <p className="font-semibold">{km(option.distance_m)} · {minutes(option.duration_minutes)}</p></div>
      <div className="rounded-lg bg-slate-50 p-3"><span className="text-slate-500">Số điểm</span>
        <p className="font-semibold">{result.stops.length}</p></div>
    </div>
    <div className="min-h-[280px] flex-1 overflow-hidden rounded-xl"><TripMap places={places} days={day} routes={routes} legProvenance={legProvenance}
      routeMode={option.mode} destination="Tuyến di chuyển" showPlaceList={false} fitBoundsOnRoutes /></div>
    <ol className="max-h-52 list-decimal space-y-2 overflow-auto pl-5 text-sm">
      {option.legs.map((leg, index) => <li key={`${leg.from_place_id}-${index}`}>
        <span className="font-medium">{result.stops[index]?.name} → {result.stops[index + 1]?.name}</span>
        <span className="block text-slate-600">{km(leg.distance_m)} · {minutes(leg.duration_minutes)}
          {leg.method === 'HAVERSINE'
            ? ' · Ước tính theo vị trí hai điểm, chưa xác minh theo đường bộ'
            : !leg.geometry ? ' · Chưa tải được đường đi trên bản đồ' : ''}</span>
      </li>)}
    </ol>
  </section>
}
