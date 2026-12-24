import { useState, type ReactNode } from 'react'
import { CalendarDays, Clock3 } from 'lucide-react'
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
