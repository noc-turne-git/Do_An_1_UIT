import type { StoredTrip } from '../../trip/services/tripService'
import { requireSupabase } from '../../../lib/supabase'
import { apiRequest } from '../../../services/api/client'

export type ItineraryPrice = {
  price_status: 'ESTIMATED' | 'UNKNOWN' | 'VERIFIED_FREE' | 'ESTIMATED_FREE'
}

export type SourcePrice = {
  source_status: ItineraryPrice['price_status'] | 'VERIFIED_PRICE' | 'DOCUMENTED_PRICE' | 'VERIFIED' | 'UNVERIFIED'
  evaluated_status?: SourcePrice['source_status']
  source_urls: string[]
  conditions: string[]
}

type CostRange = { min: number; max: number }

export type ScheduleTimeBlock = {
  kind: 'rest' | 'free_time'
  start_time: string
  end_time: string | null
}

export type TripWorkspaceDetails = {
  destination: string | null
  travelers: number | null
  budget_total_vnd: number | null
  interests: string[]
  pace: string | null
  transport_modes: string[]
  constraints: string[]
  place_coordinates: Record<string, [number, number]>
}

export type SavedItinerary = {
  cost_breakdown?: {
    accommodation_total: CostRange
    accommodation_nights: number | null
    accommodation_price_status: ItineraryPrice['price_status']
    daily_flexible_costs: Record<number, CostRange | null>
  } | null
  itinerary: {
    road_access_points?: Record<string, { latitude: number; longitude: number; label: string; visit_includes_cable_car?: boolean }>
    map_only_places?: { place_id: string; name: string; latitude: number; longitude: number }[]
    currency: string
    days: {
      day: number
      date: string | null
      day_total_cost?: CostRange | null
      price_status?: ItineraryPrice['price_status']
      start_location_id?: string | null
      end_location_id?: string | null
      departure_time?: string | null
      time_blocks?: ScheduleTimeBlock[]
      activities: (ItineraryPrice & {
        place_id: string
        shared_pass_key?: string
        arrival_time: string
        start_time: string
        departure_time: string
        travel_minutes_from_previous: number | null
        kind?: 'visit' | 'meal' | 'hotel_breakfast' | 'check_in' | 'check_out' | null
        estimated_total_cost: CostRange | null
      })[]
    }[]
    summary: ItineraryPrice & {
      summary_message: string
      total_cost: CostRange | null
      total_travel_minutes?: number
    }
    price_snapshots?: Record<string, SourcePrice>
    routing_estimate?: {
      mode: string
      total_distance_m: number
      provenance?: { method: string; source_url?: string; profile?: string; network_mode?: string; exclude?: string[] }
      legs?: {
        day: number
        from_place_id: string
        to_place_id: string
        duration_minutes: number
        distance_m: number
        method: 'OSRM' | 'HAVERSINE' | 'COLOCATED'
      }[]
    }
    budget_cost_categories?: ('food' | 'accommodation' | 'attraction_tickets' | 'local_transport')[] | null
  }
  place_names: Record<string, string>
  place_images?: Record<string, string>
  details?: TripWorkspaceDetails
}

async function tripRequestInit(userId: string, signal: AbortSignal) {
  const { data, error } = await requireSupabase().auth.getSession()
  if (error || !data.session || data.session.user.id !== userId) {
    throw new Error('Please sign in to view this trip.')
  }

  return { signal, headers: { Authorization: `Bearer ${data.session.access_token}` } }
}

export async function getSavedTrip(tripId: string, userId: string, signal: AbortSignal) {
  const path = `/api/v1/trips/${tripId}`
  const init = await tripRequestInit(userId, signal)
  const trip = await apiRequest<StoredTrip & { user_id: string; conversation_id?: string | null }>(path, init)
  // Members edit the shared workspace. The owner's planning history is private.
  if (trip.user_id && trip.user_id !== userId) return { ...trip, saved: null, conversationId: null }
  const saved = await apiRequest<SavedItinerary>(`${path}/itinerary?include_details=true`, init).catch((error: unknown) => {
    if (error && typeof error === 'object' && 'status' in error && error.status === 404) return null
    throw error
  })
  return { ...trip, saved, conversationId: trip.conversation_id }
}

export type SavedTrip = Awaited<ReturnType<typeof getSavedTrip>>
