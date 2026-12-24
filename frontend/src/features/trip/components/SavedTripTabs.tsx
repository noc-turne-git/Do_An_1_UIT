import { useRef, useState, type ReactNode } from 'react'
import { CalendarDays, Clock3, LocateFixed, MapPin } from 'lucide-react'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'

export function SavedCalendar({ itinerary, place_names: names, actions }: SavedItinerary & { actions?: ReactNode }) {
  const [selectedPlace, setSelectedPlace] = useState<PlaceDetailSelection | null>(null)
  return (
    <section>
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-2xl font-semibold tracking-tight">Calendar</h2>
          <p className="mt-1 text-sm text-neutral-500">{itinerary.days.length} days</p>
        </div>
        {actions}
      </header>
      <div className="mt-6 overflow-x-auto rounded-2xl border border-neutral-200">
        <div className="grid min-w-max" style={{ gridTemplateColumns: `repeat(${Math.max(1, itinerary.days.length)}, minmax(175px, 1fr))` }}>
          {itinerary.days.map((day) => (
            <section key={day.day} className="min-w-0 border-r border-neutral-200 last:border-0">
              <header className="border-b border-neutral-200 bg-neutral-50 p-4">
                <div className="flex items-center gap-2 font-semibold"><CalendarDays size={16} /> Day {day.day}</div>
                <time className="mt-1 block text-xs text-neutral-500">{day.date ?? 'chưa cung cấp'}</time>
              </header>
              <div className="space-y-3 p-3">
                {day.activities.map((activity, index) => {
                  const name = names[activity.place_id] ?? activity.place_id
                  const openDetails = () => setSelectedPlace({
                    placeId: activity.place_id, name,
                    visit: [`Day ${day.day}`, day.date, `${activity.start_time} – ${activity.departure_time}`].filter(Boolean).join(' · '),
                  })
                  return <article key={`${activity.place_id}-${index}`} onClick={(event) => {
                    if (!(event.target as HTMLElement).closest('button')) openDetails()
                  }} className="cursor-pointer rounded-xl border border-emerald-100 bg-emerald-50 p-3 text-emerald-950">
                    <p className="flex items-center gap-1 text-xs font-medium"><Clock3 size={12} /> {activity.start_time} – {activity.departure_time}</p>
                    <h3 className="mt-1 break-words text-sm font-semibold"><button type="button" aria-label={`View details for ${name}`} aria-haspopup="dialog" onClick={openDetails} className="cursor-pointer text-left">{name}</button></h3>
                  </article>
                })}
                {!day.activities.length && <p className="text-sm text-neutral-500">No activities planned.</p>}
              </div>
            </section>
          ))}
        </div>
      </div>
      {selectedPlace && <PlaceDetailPanel key={`${selectedPlace.placeId}-${selectedPlace.visit}`} selection={selectedPlace} onClose={() => setSelectedPlace(null)} />}
    </section>
  )
}
export function SavedPreferences({ details, actions }: SavedItinerary & { actions?: ReactNode }) {
  const preferences = [
    { title: 'Interests', values: details?.interests ?? [] },
    { title: 'Pace', values: details?.pace ? [details.pace] : [] },
    { title: 'Transport', values: details?.transport_modes ?? [] },
    { title: 'Trip requirements', values: details?.constraints ?? [] },
  ]
  return (
    <section className="max-w-3xl space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <h2 className="text-2xl font-semibold tracking-tight">Trip preferences</h2>
        {actions}
      </header>
      {preferences.map(({ title, values }) => (
        <section key={title} className="rounded-2xl border border-neutral-200 p-4">
          <h3 className="mb-3 font-semibold">{title}</h3>
          <div className="flex flex-wrap gap-2">
            {values.length ? values.map((value, index) => <span key={index} className="rounded-full bg-neutral-100 px-3 py-1.5 text-sm">{value}</span>)
              : <p className="text-sm text-neutral-500">Not specified</p>}
          </div>
        </section>
      ))}
    </section>
  )
}

export function SavedMap({ itinerary, place_names: names, details }: SavedItinerary) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [focusVersion, setFocusVersion] = useState(0)
  const mapContainer = useRef<HTMLDivElement>(null)
  const coordinates = details?.place_coordinates ?? {}
  const places = Array.from(new Set(itinerary.days.flatMap((day) => day.activities.map((activity) => activity.place_id))))
  const selected = places.find((id) => id === selectedId && coordinates[id]) ?? places.find((id) => coordinates[id])
  const point = selected ? coordinates[selected] : undefined
  const mapUrl = point ? new URLSearchParams({
    bbox: [Math.max(-180, point[1] - 0.018), Math.max(-90, point[0] - 0.018),
      Math.min(180, point[1] + 0.018), Math.min(90, point[0] + 0.018)].join(','),
    layer: 'mapnik', marker: point.join(','),
  }) : null

  function focusPlace(id: string) {
    setSelectedId(id)
    setFocusVersion((version) => version + 1)
    mapContainer.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' })
  }

  return (
    <section className="flex min-h-[360px] flex-1 flex-col gap-3" aria-label="Trip map">
      {mapUrl && <div ref={mapContainer} className="min-h-[240px] flex-[3]"><iframe key={focusVersion} title={`Map of ${selected ? names[selected] ?? selected : 'trip'}`} loading="lazy"
        className="h-full w-full rounded-2xl border border-neutral-200" src={`https://www.openstreetmap.org/export/embed.html?${mapUrl}`} /></div>}
      {!mapUrl && <p className="shrink-0 rounded-xl border border-neutral-200 p-4 text-sm text-neutral-500">Map coordinates are unavailable for these stops.</p>}
      <div role="region" aria-label="Trip places" tabIndex={0} className="grid min-h-[100px] flex-1 content-start gap-2 overflow-y-auto overscroll-contain sm:grid-cols-2">
        {places.map((id) => (
          <div key={id} className={`flex min-w-0 items-center gap-2 rounded-xl border p-3 text-sm ${selected === id ? 'border-emerald-500 bg-emerald-50' : 'border-neutral-200'}`}>
            <button type="button" onClick={() => setSelectedId(id)} disabled={!coordinates[id]} className="flex min-w-0 flex-1 items-center gap-2 text-left disabled:opacity-60">
              <MapPin size={17} className="shrink-0 text-emerald-700" /><span className="truncate">{names[id] ?? id}</span>
            </button>
            <button type="button" onClick={() => focusPlace(id)} disabled={!coordinates[id]}
              title="Focus on map" aria-label={`Focus on ${names[id] ?? id} on map`}
              className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-emerald-700 hover:bg-emerald-100 disabled:opacity-40">
              <LocateFixed size={16} />
            </button>
            <a target="_blank" rel="noreferrer" className="shrink-0 text-xs font-medium underline"
              href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(coordinates[id]?.join(',') ?? names[id] ?? id)}`}>Open map</a>
          </div>
        ))}
      </div>
    </section>
  )
}
