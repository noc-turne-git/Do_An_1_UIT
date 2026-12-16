import { useQuery } from '@tanstack/react-query'
import { CalendarDays, MapPin } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { apiRequest } from '../services/api/client'

type SharedTrip = {
  title: string | null
  destination: string | null
  start_date: string | null
  end_date: string | null
  cover_url: string | null
  activities: { day: number; name: string; start_time: string | null; end_time: string | null }[]
}

export function SharedTripPage() {
  const { token = '' } = useParams()
  const valid = /^[a-zA-Z0-9_-]{43}$/.test(token)
  const trip = useQuery({
    queryKey: ['shared-trip-view', token],
    queryFn: ({ signal }) => apiRequest<SharedTrip>('/api/v1/shared-trips/view', {
      method: 'POST', body: JSON.stringify({ token }), signal,
    }),
    enabled: valid,
    retry: false,
    gcTime: 0,
  })
  const dates = [trip.data?.start_date, trip.data?.end_date].filter(Boolean).join(' – ')
  const days = new Map<number, SharedTrip['activities']>()
  for (const activity of trip.data?.activities ?? []) {
    const day = days.get(activity.day)
    if (day) day.push(activity)
    else days.set(activity.day, [activity])
  }

  return <main className="min-h-dvh bg-slate-50 px-4 py-8 text-slate-900 sm:py-12">
    <article className="mx-auto max-w-3xl overflow-hidden rounded-2xl border border-slate-200 bg-white">
      {trip.data?.cover_url && <img src={trip.data.cover_url} alt="" referrerPolicy="no-referrer" className="aspect-[3/1] w-full object-cover"/>}
      <div className="space-y-5 p-6 sm:p-8">
        <Link to="/" referrerPolicy="no-referrer" className="text-sm font-semibold text-slate-600 hover:underline">Travelio</Link>
        {!valid || trip.isError ? <p role="alert">Could not open this trip. The share link may have expired.</p>
          : trip.isPending ? <p role="status">Loading itinerary…</p>
          : <div className="space-y-5">
            <header className="space-y-2">
              <h1 className="break-words text-3xl font-bold">{trip.data.title ?? 'Shared trip'}</h1>
              {trip.data.destination && <p className="flex items-center gap-2 text-sm text-slate-600"><MapPin size={16}/>{trip.data.destination}</p>}
              {dates && <p className="flex items-center gap-2 text-sm text-slate-600"><CalendarDays size={16}/>{dates}</p>}
            </header>
            {days.size === 0 && <p className="border-t pt-4 text-sm text-slate-600">No activities planned yet.</p>}
            {[...days].map(([day, activities]) => <section key={day} className="border-t border-slate-200 pt-4">
              <h2 className="font-semibold">Day {day}</h2>
              <ul className="mt-2 divide-y divide-slate-100">
                {activities.map((item, index) => <li key={index} className="flex flex-wrap justify-between gap-x-4 gap-y-1 py-2.5 text-sm">
                  <span className="break-words">{item.name}</span>
                  {item.start_time && <span className="text-slate-500">
                    {[item.start_time, item.end_time].filter(Boolean).map((time) => time?.slice(0, 5)).join(' – ')}
                  </span>}
                </li>)}
              </ul>
            </section>)}
          </div>}
      </div>
    </article>
  </main>
}
