import type { LineString } from 'geojson'

export type MapPlaceCategory = 'restaurant' | 'cafe' | 'hotel' | 'attraction' | 'other'

/** Callers own provenance, geocoding and itinerary decisions. */
export interface MapPlace {
  roadAccess?: { latitude: number; longitude: number; label: string }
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
/** Indexed by day ID, then departure visit index. Undefined is pending, null is unavailable. */
export type MapRoutes = ReadonlyMap<string, readonly (LineString | null | undefined)[]>

export interface MapRouting {
  source_url: string
  profile: string
  mode: string
  network_mode?: string
  exclude?: readonly string[]
  roadLegKeys?: ReadonlySet<string>
  straightLegKeys?: ReadonlySet<string> | 'all'
}

export interface TripMapProps {
  places?: readonly MapPlace[]
  days?: readonly MapDay[]
  routes?: MapRoutes
  legProvenance?: Pick<MapRouting, 'roadLegKeys' | 'straightLegKeys'>
  routeMode?: string
  destination?: string
  destinationControl?: import("react").ReactNode
  initialView?: MapView
  /** undefined = uncontrolled; null = controlled, no selection. */
  selectedPlaceId?: string | null
  onSelectPlace?: (place: MapPlace | null) => void
  onOpenPlaceDetails?: (place: MapPlace) => void
  /** Hide the built-in list when the caller already displays place cards. */
  showPlaceList?: boolean
  fitBoundsOnRoutes?: boolean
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
  routing?: MapRouting
}
