export type MapPlaceCategory = 'restaurant' | 'cafe' | 'hotel' | 'attraction' | 'other'

/** Callers own provenance, geocoding and itinerary decisions. */
export interface MapPlace {
  id: string
  name: string
  latitude?: number | null
  longitude?: number | null
  category?: MapPlaceCategory
  address?: string | null
  image?: { url: string; attribution?: string }
  cost?: string | null
  openingHours?: string | null
  rating?: number | null
  reviewCount?: number | null
  sourceLabel?: string
}
export interface MapDay {
  id: string
  label: string
  /** Ordered visits; repeated visits are supported. */
  placeIds: readonly string[]
}
export interface TripMapProps {
  places?: readonly MapPlace[]
  days?: readonly MapDay[]
  destination?: string
  destinationControl?: import("react").ReactNode
  initialView?: MapView
  /** undefined = uncontrolled; null = controlled, no selection. */
  selectedPlaceId?: string | null
  onSelectPlace?: (place: MapPlace | null) => void
  /** Hide the built-in list when the caller already displays place cards. */
  showPlaceList?: boolean
  className?: string
}

/** View framing only; never used to supply coordinates to a place. */
export interface MapView {
  center: [longitude: number, latitude: number]
  zoom: number
}

export interface TripMapData {
  places: readonly MapPlace[]
  days?: readonly MapDay[]
  initialView?: MapView
}
