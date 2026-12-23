import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Compass, Map, MapPin, Navigation, Plane } from 'lucide-react'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { useTrips } from '../../trip'
import { CardCover } from '../../trip/components/CardCover'
import type { Trip } from '../../trip/types'
import { useDiscoverPlaces } from '../../place/hooks/usePlaces'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'
import { catalogImage } from '../../place/services/catalogAdapters'
import { getDestinationAreaIds } from '../../map/destinationViews'
import { fetchCatalogPlaceDetail, type DiscoveryLocation } from '../../place/services/placeService'

function mapLink(query: string) {
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`
}

const cardClass = 'relative block h-[260px] w-[272px] max-w-full flex-none overflow-hidden rounded-[18px] text-left max-[540px]:h-[220px] max-[540px]:w-[230px] hover:shadow-lg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-700'

function CardContents({ title, detail, image, trip }: { title: string; detail?: string; image?: string; trip?: Trip }) {
  return (
    <>
      <CardCover trip={trip} image={image} className="h-full w-full object-cover"
        fallback={<div className={`grid h-full w-full place-items-center bg-gradient-to-br pb-14 ${trip ? 'from-[#1b4954] to-[#23364c] text-cyan-100' : 'from-[#526c50] to-[#1e453f] text-emerald-100'}`}>
          {trip ? <Plane size={48} strokeWidth={1.2} /> : <MapPin size={47} strokeWidth={1.2} />}
        </div>} />
      <div className="absolute inset-0 bg-gradient-to-t from-black/75 via-black/10 to-transparent" />
      <div className="absolute inset-x-4 bottom-4 space-y-1 text-white">
        {trip && <span className="mb-1 inline-block rounded-full bg-white/15 px-2.5 py-1 text-xs font-medium">Trip</span>}
        <h3 className="font-semibold leading-tight">{title}</h3>
        {detail && <p className="text-sm leading-snug text-white/90">{detail}</p>}
      </div>
    </>
  )
}

export function DiscoverPanel() {
  const profileCity = useAuthStore((state) => typeof state.preferences?.city === 'string' ? state.preferences.city.trim() : '')
  const { data: trips = [], isLoading: tripsLoading, isError: tripsError } = useTrips()
  const [coordinates, setCoordinates] = useState<{ latitude: number; longitude: number }>()
  const [locating, setLocating] = useState(false)
  const [locationError, setLocationError] = useState('')
  const [selection, setSelection] = useState<PlaceDetailSelection | null>(null)
  const location: DiscoveryLocation | undefined = coordinates ?? (profileCity ? { city: profileCity } : undefined)
  const discovery = useDiscoverPlaces(location)
  const city = discovery.data?.city ?? (coordinates ? null : profileCity)
  const mapQuery = coordinates ? `${coordinates.latitude},${coordinates.longitude}` : city
  const [exploreArea] = city ? getDestinationAreaIds(city) : []

  const locate = () => {
    if (!navigator.geolocation) {
      setLocationError('Location is unavailable on this browser.')
      return
    }
    setLocationError('')
    setLocating(true)
    navigator.geolocation.getCurrentPosition(({ coords }) => {
      setCoordinates({
        latitude: Number(coords.latitude.toFixed(3)),
        longitude: Number(coords.longitude.toFixed(3)),
      })
      setLocating(false)
    }, () => {
      setLocationError('Could not access your location. Set a location in your profile or allow location access.')
      setLocating(false)
    }, { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 })
  }

  return (
    <div className="min-w-0 flex-1 overflow-y-auto rounded-tl-[22px] bg-[#f8f8f8] py-5 max-[900px]:w-full max-[900px]:rounded-t-[20px]">
      <section className="mb-9">
        <header className="mb-4 flex min-h-10 items-center justify-between gap-3 px-[34px] max-[540px]:px-5">
          <h2 className="text-[22px] font-semibold tracking-tight">Jump back in</h2>
          {trips.length > 0 && <Link className="text-sm font-medium text-neutral-600 hover:underline" to="/trips">View trips</Link>}
        </header>
        {tripsLoading ? <p role="status" className="px-[34px] text-sm text-neutral-500">Loading trips…</p>
          : tripsError ? <p role="alert" className="px-[34px] text-sm text-neutral-600">Could not load trips.</p>
          : trips.length ? (
            <div className="flex gap-4 overflow-x-auto px-[34px] pb-2 [scrollbar-width:none] max-[540px]:px-5">
              {trips.slice(0, 5).map((trip) => (
                <Link key={trip.id} to={`/trips/${trip.id}`} className={cardClass}>
                  <CardContents trip={trip} title={trip.name}
                    detail={[trip.destination !== trip.name ? trip.destination : '', trip.when || trip.duration].filter(Boolean).join(' · ')} />
                </Link>
              ))}
            </div>
          ) : <p className="mx-[34px] rounded-xl border border-dashed border-neutral-200 bg-white p-5 text-sm text-neutral-500 max-[540px]:mx-5">Your saved trips will appear here.</p>}
      </section>

      <section className="mb-9">
        <header className="mb-4 flex flex-wrap items-center gap-3 px-[34px] max-[540px]:px-5">
          <h2 className="flex min-w-0 items-center gap-2 text-[22px] font-semibold tracking-tight">
            {city ? <>For you in <MapPin className="shrink-0" size={19} /><span className="min-w-0 break-words">{city}</span></>
              : <>For you nearby <MapPin className="shrink-0" size={19} /></>}
          </h2>
          {mapQuery && <a href={mapLink(mapQuery)} target="_blank" rel="noreferrer"
            className="inline-flex items-center gap-2 rounded-full border border-neutral-200 px-3.5 py-2 text-sm">
            <Map size={16} /> Map
          </a>}
          <Link to={exploreArea ? `/explore?area=${exploreArea}` : '/explore'} className="ml-auto text-sm text-neutral-700 hover:underline">Explore</Link>
        </header>
        {discovery.isFetching ? <p role="status" className="px-[34px] text-sm text-neutral-500">Finding places…</p>
          : discovery.isError ? <div className="mx-[34px] rounded-xl border bg-white p-5 text-sm max-[540px]:mx-5">
            <p role="alert" className="text-neutral-600">Could not load places for your location.</p>
            <button type="button" onClick={() => void discovery.refetch()} className="mt-3 rounded-full border px-3 py-1.5">Try again</button>
          </div> : discovery.data?.places.length ? (
            <div className="flex gap-4 overflow-x-auto px-[34px] pb-2 [scrollbar-width:none] max-[540px]:px-5">
              {discovery.data.places.map((place) => {
                const image = catalogImage(place.photos)
                return (
                  <button key={place.id} type="button" className={`${cardClass} cursor-pointer`} aria-haspopup="dialog"
                    onClick={() => setSelection({ placeId: place.id, name: place.name, place: {
                      id: place.id, name: place.name, category: place.category, location: place.address ?? '',
                      rating: place.rating == null ? '' : String(place.rating), image: image?.url ?? '',
                      mapPlace: { id: place.id, name: place.name, latitude: place.latitude, longitude: place.longitude, image },
                    } })}>
                    <CardContents title={place.name} image={image?.url} detail={[place.category, place.rating != null ? `★ ${place.rating}` : '', place.distance_km != null ? `${place.distance_km.toFixed(1)} km` : ''].filter(Boolean).join(' · ')} />
                  </button>
                )
              })}
            </div>
          ) : <div className="mx-[34px] rounded-xl border border-dashed border-neutral-200 bg-white p-5 text-sm text-neutral-600 max-[540px]:mx-5">
            <Compass size={25} className="mb-2 text-neutral-400" />
            <p>{location ? `No places found ${city ? `in ${city}` : 'near your location'}.` : 'Set your location in your profile or use your current location to discover nearby places.'}</p>
            <button type="button" onClick={locate} disabled={locating} className="mt-4 inline-flex gap-2 rounded-full bg-neutral-900 px-4 py-2 font-medium text-white disabled:opacity-50">
              <Navigation size={15} /> {locating ? 'Locating…' : 'Use current location'}
            </button>
            {locationError && <p role="alert" className="mt-3 text-sm text-red-600">{locationError}</p>}
          </div>}
      </section>
      {selection && <PlaceDetailPanel key={selection.placeId} selection={selection} loadPlaceDetail={fetchCatalogPlaceDetail} onClose={() => setSelection(null)} />}
    </div>
  )
}
