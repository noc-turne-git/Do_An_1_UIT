import { requireSupabase } from '../../../lib/supabase'
import type { StoredTrip } from '../../trip/services/tripService'
import { apiRequest } from '../../../services/api/client'

export type SavedItinerary = {
  itinerary: {
    days: {
      day: number
      date: string
      activities: {
        place_id: string
        arrival_time: string
        start_time: string
        departure_time: string
        travel_minutes_from_previous: number | null
      }[]
    }[]
    summary: { summary_message: string }
  }
  place_names: Record<string, string>
}

export async function getSavedTrip(tripId: string, userId: string, signal: AbortSignal) {
  const { data, error } = await requireSupabase().auth.getSession()
  if (error || !data.session || data.session.user.id !== userId) {
    throw new Error('Please sign in to view this trip.')
  }

  const path = `/api/v1/trips/${tripId}`
  const init = { signal, headers: { Authorization: `Bearer ${data.session.access_token}` } }
  const [trip, saved] = await Promise.all([
    apiRequest<StoredTrip & { user_id: string }>(path, init),
    apiRequest<SavedItinerary>(`${path}/itinerary`, init).catch((error: unknown) => {
      if (error && typeof error === 'object' && 'status' in error && error.status === 404) return null
      throw error
    }),
  ])
  return { ...trip, saved }
}

export type SavedTrip = Awaited<ReturnType<typeof getSavedTrip>>
