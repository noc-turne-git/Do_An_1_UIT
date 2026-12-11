import { TripDetailRedesign } from '../features/trip/components/TripDetailRedesign'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useAuthStore } from '../features/auth/store/useAuthStore'
import { ItineraryBoard } from '../features/itinerary'
import { getSavedTrip } from '../features/itinerary/services/itineraryService'

const tripUuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i

function SavedTripPage({ tripId }: { tripId: string }) {
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  const { data, isPending, isError } = useQuery({
    queryKey: ['saved-trip', tripId, userId],
    queryFn: ({ signal }) => getSavedTrip(tripId, userId!, signal),
    enabled: ready && Boolean(userId),
    retry: false,
  })

  return (
    <main className="mx-auto w-full max-w-4xl p-5 sm:p-8">
      <Link className="text-sm underline" to="/trips">Back to trips</Link>
      {!ready ? <p role="status">Loading trip…</p>
        : !userId ? <p>Sign in to view this trip.</p>
        : isPending ? <p role="status">Loading trip…</p>
        : isError ? <p role="alert">Could not load this trip.</p>
        : <>
          <h1 className="mt-4 text-2xl font-semibold">{data.title ?? 'Trip'}</h1>
          {data.saved ? <ItineraryBoard {...data.saved} /> : <p className="mt-4">No saved itinerary.</p>}
        </>}
    </main>
  )
}

export function TripPage() {
  const { tripId } = useParams()
  if (tripId && tripUuid.test(tripId)) return <SavedTripPage tripId={tripId} />
  return <TripDetailRedesign key={tripId} />
}
