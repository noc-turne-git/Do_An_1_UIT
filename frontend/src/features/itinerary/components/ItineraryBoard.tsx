import type { SavedItinerary } from '../services/itineraryService'

export function ItineraryBoard({ itinerary, place_names: placeNames }: SavedItinerary) {
  return (
    <section aria-label="Itinerary" className="mt-6 space-y-5">
      <h2 className="text-xl font-semibold">Itinerary</h2>
      {itinerary.summary.summary_message && (
        <p className="whitespace-pre-wrap break-words rounded-xl bg-neutral-50 p-4 text-sm text-neutral-700">
          {itinerary.summary.summary_message}
        </p>
      )}
      {itinerary.days.map((day) => (
        <section key={day.day} className="rounded-xl border border-neutral-200 p-4">
          <h3 className="font-semibold">Day {day.day} · <time dateTime={day.date}>{day.date}</time></h3>
          {day.activities.length === 0 && <p className="mt-2 text-sm text-neutral-600">No activities planned.</p>}
          <ul className="divide-y divide-neutral-100">
            {day.activities.map((activity, index) => (
              <li key={`${activity.place_id}-${index}`} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-3">
                <span className="whitespace-nowrap text-sm tabular-nums text-neutral-700">
                  <time>{activity.start_time}</time>–<time>{activity.departure_time}</time>
                </span>
                <span className="min-w-0 break-words font-medium">{placeNames[activity.place_id] ?? activity.place_id}</span>
                {activity.arrival_time !== activity.start_time && (
                  <span className="text-sm text-neutral-600">Arrival <time>{activity.arrival_time}</time></span>
                )}
                {activity.travel_minutes_from_previous != null && (
                  <span className="text-sm text-neutral-600">{activity.travel_minutes_from_previous} min travel</span>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </section>
  )
}
