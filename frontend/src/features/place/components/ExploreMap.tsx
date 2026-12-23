import { lazy, Suspense, useMemo, type ReactNode } from 'react'
import type { MapPlace } from '../../map/types'
import { getDestinationView } from '../../map/destinationViews'
import type { Place } from '../types'

const TripMap = lazy(() => import('../../map/components/TripMap').then((module) => ({ default: module.TripMap })))

export function ExploreMap({ location, destinationControl, places, selectedPlaceId, onSelectPlace, onOpenPlaceDetails }: {
  location: string
  destinationControl: ReactNode
  places: Place[]
  selectedPlaceId: string | null
  onSelectPlace: (id: string | null) => void
  onOpenPlaceDetails: (id: string) => void
}) {
  const initialView = useMemo(() => getDestinationView(location), [location])
  const mapPlaces = useMemo<MapPlace[]>(() => places.flatMap((place) => place.mapPlace ? [place.mapPlace] : []), [places])

  return <aside className="explore-map-panel" aria-label="Explore map">
    <Suspense fallback={<div className="explore-map-loading" role="status">Đang tải bản đồ…</div>}>
      <TripMap key={location} destination={location} destinationControl={destinationControl} places={mapPlaces} initialView={initialView}
        selectedPlaceId={selectedPlaceId} onSelectPlace={(place) => onSelectPlace(place?.id ?? null)}
        onOpenPlaceDetails={(place) => onOpenPlaceDetails(place.id)}
        showPlaceList={false} className="explore-map" />
    </Suspense>
  </aside>
}
