import { useState, type ReactNode } from 'react'
import { BedDouble, CalendarDays, MapPin, Route, Utensils } from 'lucide-react'
import type { ItineraryPrice, SavedItinerary, SourcePrice } from '../services/itineraryService'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'
import { CardCover } from '../../trip/components/CardCover'

const amountFormat = new Intl.NumberFormat('vi-VN')

function displayCost(status: ItineraryPrice['price_status'], cost: { min: number; max: number } | null, currency: string, scopedTotal = false) {
  if (status === 'UNKNOWN' || cost == null) return 'Cost unknown'
  if (status === 'ESTIMATED_FREE' && !scopedTotal) return 'Estimated free'
  if (status === 'VERIFIED_FREE' && !scopedTotal) return 'Free'
  const low = amountFormat.format(cost.min)
  const range = cost.min === cost.max ? low : `${low}–${amountFormat.format(cost.max)}`
  return scopedTotal ? `${range} ${currency}` : `Estimated ${range} ${currency}`
}

const sourceLabels: Record<SourcePrice['source_status'], string> = {
  VERIFIED_PRICE: 'Verified source price',
  VERIFIED: 'Verified source price',
  VERIFIED_FREE: 'Verified free admission',
  DOCUMENTED_PRICE: 'Documented source price',
  ESTIMATED: 'Estimated source price',
  ESTIMATED_FREE: 'Estimated free admission',
  UNVERIFIED: 'Unverified source price',
  UNKNOWN: 'Source price unknown',
}

const transportLabels: Record<string, string> = {
  walking: 'Walking', bicycle: 'Bicycle', motorbike: 'Motorbike',
  car: 'Car', public_transport: 'Public transport',
}

function PriceSource({ source }: { source: SourcePrice }) {
  const links = source.source_urls.filter((link) => {
    try {
      return ['https:', 'http:'].includes(new URL(link).protocol)
    } catch {
      return false
    }
  })
  if (!links.length && !source.conditions.some(Boolean)) {
    return <span className="text-sm text-neutral-600">{sourceLabels[source.source_status]}</span>
  }
  return (
    <details className="basis-full text-sm text-neutral-600">
      <summary className="cursor-pointer">{sourceLabels[source.source_status]}</summary>
      {source.conditions.filter(Boolean).map((condition, index) => <p key={index}>{condition}</p>)}
      {links.map((link, index) => (
        <a className="mr-3 underline" key={index} href={link} target="_blank" rel="noreferrer">
          {links.length === 1 ? 'Source' : `Source ${index + 1}`}
        </a>
      ))}
    </details>
  )
}

export function ItineraryBoard({ itinerary, place_names: placeNames, place_images: placeImages, cost_breakdown: costs, actions }: SavedItinerary & { actions?: ReactNode }) {
  const [showTravel, setShowTravel] = useState(true)
  const [selectedPlace, setSelectedPlace] = useState<PlaceDetailSelection | null>(null)
  const excludesTransport = itinerary.budget_cost_categories != null
    && !itinerary.budget_cost_categories.includes('local_transport')
  const route = itinerary.routing_estimate
  const unknownPrices = Object.entries(itinerary.price_snapshots ?? {})
    .filter(([, price]) => price.evaluated_status === 'UNKNOWN')
  return (
    <section aria-label="Itinerary" className="mx-auto w-full max-w-5xl space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-3xl font-semibold tracking-tight text-neutral-950">Itinerary</h2>
          <p className="mt-1.5 text-sm text-neutral-500">{itinerary.days.length} days · {itinerary.days.reduce((sum, day) => sum + day.activities.length, 0)} scheduled activities</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions}
          <button type="button" aria-pressed={showTravel} onClick={() => setShowTravel((value) => !value)}
            className={`inline-flex items-center gap-2 rounded-full border px-4 py-2 text-sm font-medium ${showTravel ? 'bg-neutral-950 text-white' : 'bg-white text-neutral-600'}`}>
            <Route size={16} /> Travel details
          </button>
        </div>
      </header>
      <div className="space-y-2 rounded-2xl border border-neutral-200 bg-neutral-50 p-4">
      <p className="text-sm font-medium text-neutral-800">
        {excludesTransport ? 'Estimated in-scope cost (excluding transport)' : 'In-scope cost'}
        {' · '}{displayCost(itinerary.summary.price_status, itinerary.summary.total_cost, itinerary.currency, excludesTransport)}
      </p>
      {costs && <p className="text-sm text-neutral-700">
        Accommodation{costs.accommodation_nights ? ` (${costs.accommodation_nights} nights)` : ''}
        {' · '}{displayCost(costs.accommodation_price_status, costs.accommodation_total, itinerary.currency)}
      </p>}
      {route && showTravel && (
        <p className="text-sm text-neutral-700">
          {transportLabels[route.mode] ?? route.mode} · Estimated {itinerary.summary.total_travel_minutes} min
          {' · '}{amountFormat.format(route.total_distance_m / 1000)} km on legs with route estimates.
          {route.mode === 'public_transport' && ' Routes, stops, service areas and schedules are unverified.'}
          {(route.provenance?.method === 'HAVERSINE' || route.legs?.some((leg) => leg.method === 'HAVERSINE'))
            && ' Some transfers use straight-line estimates.'}
          {route.mode === 'motorbike' && route.provenance?.network_mode === 'car'
            && ' Uses car-road estimates; motorcycle-specific restrictions are unverified.'}
        </p>
      )}
      {itinerary.summary.summary_message && !itinerary.summary.summary_message.startsWith('CP-SAT') && (
        <p className="whitespace-pre-wrap break-words text-sm text-neutral-700">
          {itinerary.summary.summary_message}
        </p>
      )}
      </div>
      {itinerary.days.map((day) => (
        <section key={day.day} className="space-y-4">
          <header className="flex items-center gap-3">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-neutral-950 text-sm font-semibold text-white">{day.day}</span>
            <div>
              <h3 className="font-semibold">Day {day.day}</h3>
              <p className="flex items-center gap-1 text-sm text-neutral-500"><CalendarDays size={14} /> <time dateTime={day.date ?? undefined}>{day.date ?? 'chưa cung cấp'}</time></p>
              {costs?.daily_flexible_costs[day.day] && <p className="text-sm text-neutral-600">
                Flexible costs · {displayCost(day.price_status ?? 'ESTIMATED', costs.daily_flexible_costs[day.day], itinerary.currency)}
              </p>}
              {showTravel && day.start_location_id && itinerary.road_access_points?.[day.start_location_id] &&
                <p className="text-sm text-neutral-600">Điểm đón · {itinerary.road_access_points[day.start_location_id].label}</p>}
              {showTravel && day.end_location_id && itinerary.road_access_points?.[day.end_location_id] &&
                <p className="text-sm text-neutral-600">Điểm trả · {itinerary.road_access_points[day.end_location_id].label}</p>}
            </div>
          </header>
          {day.activities.length === 0 && <p className="mt-2 text-sm text-neutral-600">No activities planned.</p>}
          <ul className="relative ml-5 space-y-4 border-l border-neutral-200 pl-6">
            {day.activities.map((activity, index) => {
              const source = itinerary.price_snapshots?.[activity.place_id]
              const chargeActivity = activity.kind !== 'check_out' && activity.kind !== 'hotel_breakfast'
              const Icon = activity.kind === 'meal' ? Utensils : ['check_in', 'check_out', 'hotel_breakfast'].includes(activity.kind ?? '') ? BedDouble : MapPin
              const openDetails = () => setSelectedPlace({
                placeId: activity.place_id, name: placeNames[activity.place_id] ?? activity.place_id,
                visit: [`Day ${day.day}`, day.date, `${activity.start_time} – ${activity.departure_time}`].filter(Boolean).join(' · '),
              })
              return (
                <li key={`${activity.place_id}-${index}`} onClick={(event) => {
                  if (!(event.target as HTMLElement).closest('button, a, details, summary')) openDetails()
                }} className="relative cursor-pointer rounded-2xl border border-neutral-200 p-4">
                  <span className="absolute -left-[31px] top-8 h-3 w-3 rounded-full border-[3px] border-white bg-neutral-400 shadow-sm" />
                  <div className="flex gap-4">
                    <div className="h-16 w-16 shrink-0 overflow-hidden rounded-xl bg-emerald-50 text-emerald-700">
                      <CardCover
                        image={placeImages?.[activity.place_id]}
                        className="h-full w-full object-cover"
                        fallback={<span className="grid h-full w-full place-items-center"><Icon size={25} aria-hidden="true" /></span>}
                      />
                    </div>
                    <div className="min-w-0 flex-1 space-y-1">
                      <h4 className="break-words font-semibold"><button type="button" aria-label={`View details for ${placeNames[activity.place_id] ?? activity.place_id}`} aria-haspopup="dialog" onClick={openDetails} className="cursor-pointer text-left hover:text-[#087f8c]">{placeNames[activity.place_id] ?? activity.place_id}</button></h4>
                      {showTravel && itinerary.road_access_points?.[activity.place_id] && (
                        <p className="text-sm text-neutral-600">{itinerary.road_access_points[activity.place_id].visit_includes_cable_car
                          ? 'Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, chưa gồm thời gian xếp hàng.'
                          : `Đường bộ đến ${itinerary.road_access_points[activity.place_id].label}. Chưa tính chặng đi tàu.`}</p>
                      )}
                      <p className="whitespace-nowrap text-sm tabular-nums text-neutral-600">
                        <time>{activity.start_time}</time> – <time>{activity.departure_time}</time>
                      </p>
                      <p className="text-sm font-medium text-neutral-700">
                        {activity.shared_pass_key && activity.estimated_total_cost?.max === 0 ? 'Included in shared ticket' : displayCost(activity.price_status, activity.estimated_total_cost, itinerary.currency)}
                      </p>
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 pl-20">
                  {activity.arrival_time !== activity.start_time && (
                    <span className="text-sm text-neutral-600">Arrival <time>{activity.arrival_time}</time></span>
                  )}
                  {showTravel && activity.travel_minutes_from_previous != null && (
                    <span className="text-sm text-neutral-600">{route ? 'Estimated ' : ''}{activity.travel_minutes_from_previous} min travel</span>
                  )}
                  {source && chargeActivity && <PriceSource source={source} />}
                  </div>
                </li>
              )
            })}
          </ul>
        </section>
      ))}
      {unknownPrices.length > 0 && (
        <details className="text-sm text-neutral-700">
          <summary className="cursor-pointer">Unscheduled places with unknown costs</summary>
          <ul className="mt-2 space-y-2">
            {unknownPrices.map(([id, source]) => (
              <li key={id}>
                <span className="font-medium">{placeNames[id] ?? id}</span>
                <div><PriceSource source={source} /></div>
              </li>
            ))}
          </ul>
        </details>
      )}
      {selectedPlace && <PlaceDetailPanel key={`${selectedPlace.placeId}-${selectedPlace.visit}`} selection={selectedPlace} onClose={() => setSelectedPlace(null)} />}
    </section>
  )
}
