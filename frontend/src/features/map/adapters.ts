import { categoryFromTypes } from './model'
import type { MapDay, MapPlace } from './types'

/** Structural subsets of shared/contracts.py; no runtime dependency on agents. */
export interface PlaceMapInput {
  place_id: string
  name: string
  types?: readonly string[]
  category?: string
  location?: { latitude?: number | null; longitude?: number | null; address?: string | null }
  latitude?: number | null
  longitude?: number | null
  rating?: number | null
  user_rating_count?: number | null
}
export function toMapPlace(place: PlaceMapInput): MapPlace {
  return { id: place.place_id, name: place.name,
    latitude: place.location ? place.location.latitude : place.latitude,
    longitude: place.location ? place.location.longitude : place.longitude,
    address: place.location?.address, rating: place.rating, reviewCount: place.user_rating_count,
    category: categoryFromTypes([place.category ?? '', ...(place.types ?? [])].filter(Boolean)) }
}
/** Preserve activity array order; do not infer a route. */
export function toMapDays(itinerary: { days: readonly { day: number; date?: string; activities: readonly { place_id: string }[] }[] }): MapDay[] {
  return itinerary.days.map((day) => ({ id: String(day.day), label: `Ngày ${day.day}${day.date ? ` · ${day.date}` : ''}`,
    placeIds: day.activities.map((activity) => activity.place_id) }))
}
