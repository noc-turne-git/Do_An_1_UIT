import { useState } from 'react'
import { TripMap } from '../../map/components/TripMap'
import { CATEGORY_META } from '../../map/model'
import type { MapPlace, TripMapProps } from '../../map/types'
import { PlaceDetailPanel } from './PlaceDetailPanel'

/** Compose the map preview with catalog details without remounting the map. */
export function PlaceDetailsMap(props: Omit<TripMapProps, 'onOpenPlaceDetails'>) {
  const [place, setPlace] = useState<MapPlace | null>(null)
  return <>
    <TripMap {...props} onOpenPlaceDetails={setPlace} />
    {place && <PlaceDetailPanel key={place.id} selection={{
      placeId: place.id, name: place.name,
      place: {
        id: place.id, name: place.name, category: CATEGORY_META[place.category ?? 'other'].label,
        location: place.address ?? '', image: place.image?.url ?? '',
        rating: place.rating == null ? '' : String(place.rating), mapPlace: place,
      },
    }} onClose={() => setPlace(null)} />}
  </>
}
