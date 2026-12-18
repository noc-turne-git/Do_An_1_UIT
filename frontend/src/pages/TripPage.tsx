import { TripDetailRedesign } from '../features/trip/components/TripDetailRedesign'
import { Link, useParams } from 'react-router-dom'
import { useAuthStore } from '../features/auth/store/useAuthStore'
import { SavedTripDetail } from '../features/trip/components/SavedTripDetail'
import { useSavedTrip } from '../features/trip/hooks/useSavedTrip'

const tripUuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i

function SavedTripPage({ tripId }: { tripId: string }) {
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  const { data, isPending, isError } = useSavedTrip(tripId)

  if (ready && userId && !isPending && !isError && data) {
    return <SavedTripDetail tripId={tripId} title={data.title} saved={data.saved} conversationId={data.conversationId} />
  }

  return (
    <main className="mx-auto w-full max-w-4xl p-5 sm:p-8">
      <Link className="text-sm underline" to="/trips">Back to trips</Link>
      {!ready ? <p role="status">Loading trip…</p>
        : !userId ? <p>Sign in to view this trip.</p>
        : isPending ? <p role="status">Loading trip…</p>
        : <p role="alert">Could not load this trip.</p>}
    </main>
  )
}

export function TripPage() {
  const { tripId } = useParams()
  if (tripId && tripUuid.test(tripId)) return <SavedTripPage tripId={tripId} />
  return <TripDetailRedesign key={tripId} />
}
