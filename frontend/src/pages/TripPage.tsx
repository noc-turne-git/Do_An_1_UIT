import { SavedTripDetail } from '../features/trip/components/SavedTripDetail'
import { TripDetailRedesign } from '../features/trip/components/TripDetailRedesign'
import { JoinTrip } from '../features/trip/components/TripActions'
import { Link, useLocation, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useAuthStore } from '../features/auth/store/useAuthStore'
import { LoginModal } from '../features/auth/components/LoginModal'
import { useState } from 'react'
import { loadWorkspace } from '../features/itinerary/services/workspaceService'
import { getSavedTrip } from '../features/itinerary/services/itineraryService'

const tripUuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i

export function TripPage() {
  const { tripId = '' } = useParams()
  const location = useLocation()
  const editWorkspace = new URLSearchParams(location.search).get('workspace') === 'edit'
  const invitation = location.hash.match(/^#invite=([a-zA-Z0-9_-]{43})$/)?.[1]
  const [loginOpen, setLoginOpen] = useState(false)
  const valid = tripUuid.test(tripId)
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  const { data, isPending, isError } = useQuery({
    queryKey: ['saved-trip', tripId, userId],
    queryFn: ({ signal }) => getSavedTrip(tripId, userId!, signal),
    enabled: valid && !invitation && ready && Boolean(userId),
    retry: false,
  })

  const workspace = useQuery({
    queryKey: ['trip-workspace', tripId, userId],
    queryFn: ({ signal }) => loadWorkspace(tripId, signal),
    enabled: valid && !invitation && ready && Boolean(userId),
    retry: false,
  })

  if (!valid) return <Link to="/trips">Back to trips</Link>
  if (invitation && ready && userId) return <JoinTrip key={invitation} token={invitation} />
  if (invitation && ready) return <section className="space-y-3 p-8">
    <h1 className="text-xl font-semibold">Trip invitation</h1>
    <p className="text-sm text-slate-600">Sign in to accept this invitation.</p>
    <button type="button" className="rounded-xl bg-slate-900 px-4 py-2 text-sm text-white"
      onClick={() => setLoginOpen(true)}>Sign in</button>
    {loginOpen && <LoginModal returnTo={`/trips/${tripId}#invite=${invitation}`} onClose={() => setLoginOpen(false)}/>}
  </section>
  if (data?.saved && !editWorkspace && ready && userId) {
    return <SavedTripDetail tripId={tripId} title={data.title} saved={data.saved} conversationId={data.conversationId} />
  }
  if (data && workspace.data && ready && userId) {
    return <TripDetailRedesign key={`${userId}:${tripId}`} tripId={tripId} userId={userId} trip={data} workspace={workspace.data} />
  }
  return <div className="p-6">
    <Link className="text-sm underline" to="/trips">Back to trips</Link>
    {!ready || (userId && (isPending || workspace.isPending)) ? <p role="status">Loading trip…</p>
      : !userId ? <p>Sign in to view this trip.</p>
      : (isError || workspace.isError) && <p role="alert">Could not load this trip.</p>}
  </div>
}
