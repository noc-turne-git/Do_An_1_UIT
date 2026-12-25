import { useMemo, useRef, useState } from 'react'
import {
  Check,
  ChevronDown,
  MapPin,
  Plus,
  Search,
  Map,
  List,
  X,
} from 'lucide-react'

import { useExplorePlaces, useSavedPlaces, usePlaceAreas, usePlaceSearch } from '../hooks/usePlaces'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { useTrips } from '../../trip/hooks/useTrips'
import type { Trip } from '../../trip/types'
import { addTripIdea } from '../../itinerary/services/workspaceService'
import { PlaceCard } from './PlaceCard'
import { ExploreMap } from './ExploreMap'
import { getDestinationAreaIds, getDestinationView } from '../../map/destinationViews'
import { hasCoordinates, normalizeMapSearch } from '../../map/model'
import { PlaceDetailPanel } from './PlaceDetailPanel'
import type { Place } from '../types'
import { CardCover } from '../../trip/components/CardCover'
import './ExploreView.css'

const categories = [
  'For you',
  'Experiences',
  'Restaurants',
  'Cafes',
  'Stays',
  'Locations',
]

type Toast = {
  id: number
  message: string
}

export function ExploreView() {
  const [category, setCategory] = useState('For you')
  const [query, setQuery] = useState('')

  const areas = usePlaceAreas()
  const [params, setParams] = useSearchParams()
  const requestedArea = params.get('area')
  const profileCity = useAuthStore((state) => typeof state.preferences.city === 'string' ? state.preferences.city : '')
  const profileAreaIds = getDestinationAreaIds(profileCity)
  const profileLocation = normalizeMapSearch(profileCity.split(',')[0])
  const area = areas.data?.find((item) => item.id === requestedArea)
    ?? areas.data?.find((item) => normalizeMapSearch(item.name) === profileLocation)
    ?? areas.data?.find((item) => profileAreaIds.includes(item.id))
  const location = area?.name ?? 'Choose a location'
  const catalog = useExplorePlaces(area?.id ?? '')
  const { data = [] } = catalog
  const { isLoading, isError, error, refetch } = area ? catalog : areas
  const [showLocationPicker, setShowLocationPicker] = useState(false)

  const [mobileMap, setMobileMap] = useState(() => params.get('view') === 'map')
  const [selectedPlaceId, setSelectedPlaceId] = useState<string | null>(null)
  const [detail, setDetail] = useState<Place | null>(null)

  const [savePlace, setSavePlace] = useState<{
    id: string
    name: string
  } | null>(null)

  const [toasts, setToasts] = useState<Toast[]>([])
  const toastId = useRef(0)

  const saved = useSavedPlaces()
  const savedIds = new Set(saved.data?.map((place) => place.id))

  const kind = { Experiences: 'attraction', Restaurants: 'restaurant', Cafes: 'cafe', Stays: 'hotel', Locations: 'other' }[category]
  const filtered = useMemo(() => {
    const search = normalizeMapSearch(query)
    return data.filter((place) =>
      normalizeMapSearch(`${place.name} ${place.location} ${place.category}`).includes(search)
      && (!kind || place.mapPlace?.category === kind),
    )
  }, [data, query, kind])
  const activePlaceId = filtered.some((place) => place.id === selectedPlaceId) ? selectedPlaceId : null
  const activeDetail = detail?.areaId === area?.id ? detail : null

  function showToast(message: string) {
    const id = ++toastId.current

    setToasts((current) => [...current, { id, message }])

    window.setTimeout(() => {
      setToasts((current) => current.filter((toast) => toast.id !== id))
    }, 2600)
  }

  const searchPlaces = usePlaceSearch()
  const searchVersion = useRef(0)

  function changeQuery(value: string) {
    searchVersion.current++
    setQuery(value)
    setSelectedPlaceId(null)
  }

  function changeArea(id: string) {
    setDetail(null)
    setParams((current) => {
      const next = new URLSearchParams(current)
      next.set('area', id)
      return next
    }, { replace: true })
  }

  function openDetails(place: Place) {
    setSelectedPlaceId(place.mapPlace && hasCoordinates(place.mapPlace) ? place.id : null)
    setDetail(place)
  }

  async function submitSearch() {
    const search = normalizeMapSearch(query)
    if (!search) return
    const version = ++searchVersion.current
    setShowLocationPicker(false)
    try {
      const match = await searchPlaces(search, kind)
      if (version !== searchVersion.current) return
      if (!match?.area_id) {
        showToast('No matching places with coordinates')
        return
      }
      changeArea(match.area_id)
      setSelectedPlaceId(match.place_id)
      setMobileMap(true)
    } catch {
      if (version === searchVersion.current) showToast('Could not search places. Please try again.')
    }
  }

  function handleSave(place: Place) {
    const isSaved = savedIds.has(place.id)
    saved.setSaved(place.id, !isSaved, () => showToast(
      isSaved ? `${place.name} removed from saved places` : `${place.name} saved`,
    ))
  }

  return (
    <div className={`explore-view relative bg-white ${mobileMap ? 'explore-view--map' : ''}`}>
      {/* =========================================================
          LEFT CONTENT
      ========================================================== */}

      <section className="explore-content min-h-0 min-w-0 overflow-y-auto">
        <div className="mx-auto max-w-[900px] px-6 py-7 sm:px-8">
          {/* SEARCH */}
          <div className="mb-5 flex gap-3">
            <div className="relative min-w-0 flex-1">
              <Search
                size={19}
                className="absolute left-4 top-1/2 -translate-y-1/2 text-neutral-500"
              />

              <input
                value={query}
                onChange={(event) => changeQuery(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.nativeEvent.isComposing) void submitSearch()
                }}
                aria-label="Search places"
                placeholder="Search places"
                className="h-[52px] w-full rounded-full border border-neutral-200 bg-neutral-50 pl-12 pr-5 text-[15px] outline-none transition focus:border-neutral-400 focus:bg-white"
              />

              {query && (
                <button
                  onClick={() => changeQuery('')}
                  className="absolute right-3 top-1/2 grid h-7 w-7 -translate-y-1/2 place-items-center rounded-full bg-neutral-200 text-neutral-600 transition hover:bg-neutral-300"
                >
                  <X size={15} />
                </button>
              )}
            </div>
          </div>

          {/* CATEGORY */}
          <div className="mb-7 flex gap-1 overflow-x-auto border-b border-neutral-100 pb-1 scrollbar-none">
            {categories.map((item) => (
              <button
                key={item}
                onClick={() => { searchVersion.current++; setCategory(item) }}
                className={`relative shrink-0 px-4 py-3 text-[14px] font-medium transition ${
                  category === item
                    ? 'text-black'
                    : 'text-neutral-500 hover:text-black'
                }`}
              >
                {item}

                {category === item && (
                  <span className="absolute bottom-[-1px] left-4 right-4 h-[2px] rounded-full bg-black" />
                )}
              </button>
            ))}
          </div>

          {/* SECTION TITLE */}
          <div className="mb-5 flex items-end justify-between">
            <div>
              <h2 className="text-[21px] font-semibold tracking-[-0.02em]">
                {category === 'For you' ? 'Places to explore' : category}
              </h2>

              {area && <p className="mt-1 text-sm text-neutral-500">Places worth discovering in {location}</p>}
            </div>

          </div>

          {saved.isError && <p role="alert">Could not load saved places. <button onClick={() => void saved.refetch()}>Retry</button></p>}
          {saved.saveFailed && <p role="alert">Could not update saved places. Please try again.</p>}
          {/* PLACES */}
          {isError ? (
            <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
              <p>{error instanceof Error ? error.message : 'Không tải được địa điểm.'}</p>
              <button type="button" className="mt-2 cursor-pointer font-medium underline" onClick={() => { void refetch() }}>Thử lại</button>
            </div>
          ) : isLoading ? (
            <div className="grid gap-5 sm:grid-cols-2">
              {[1, 2, 3, 4].map((item) => (
                <div
                  key={item}
                  className="h-[340px] animate-pulse rounded-2xl bg-neutral-100"
                />
              ))}
            </div>
          ) : filtered.length ? (
            <div className="grid gap-x-5 gap-y-8 sm:grid-cols-2">
              {filtered.map((place) => (
                <PlaceCard
                  key={place.id}
                  place={place}
                  saved={savedIds.has(place.id)}
                  saving={saved.saving || !saved.isSuccess}
                  onToggleSaved={saved.userId ? () => handleSave(place) : undefined}
                  onAddToTrip={saved.userId ? () =>
                    setSavePlace({
                      id: place.id,
                      name: place.name,
                    }) : undefined
                  }
                  onOpenDetails={() => openDetails(place)}
                  selected={activePlaceId === place.id}
                />
              ))}
            </div>
          ) : (
            <div className="py-20 text-center">
              <div className="mx-auto mb-4 grid h-14 w-14 place-items-center rounded-full bg-neutral-100">
                <Search size={22} className="text-neutral-500" />
              </div>

              <p className="font-medium text-neutral-900">
                {area ? 'No places found' : 'Choose a location to explore'}
              </p>

              {area && <p className="mt-1 text-sm text-neutral-500">Try another search.</p>}
              {!area && <button type="button" onClick={() => { setMobileMap(true); setShowLocationPicker(true) }}
                className="mt-3 rounded-full border border-neutral-200 px-4 py-2 text-sm">Choose location</button>}
            </div>
          )}
        </div>
      </section>

      {/* =========================================================
          MAP
      ========================================================== */}

      {areas.data && <ExploreMap location={location} places={filtered} selectedPlaceId={activePlaceId}
        onSelectPlace={setSelectedPlaceId}
        onOpenPlaceDetails={(id) => {
          const place = filtered.find((item) => item.id === id)
          if (place) openDetails(place)
        }}
        destinationControl={
          <div className="relative">
            <button
              aria-expanded={showLocationPicker}
              onClick={() => setShowLocationPicker((value) => !value)}
              className="group flex items-center gap-1.5 text-left"
            >
              <span className="text-[25px] font-semibold tracking-[-0.02em] text-neutral-950">
                {location}
              </span>

              <ChevronDown
                size={19}
                strokeWidth={2.2}
                className={`mt-1 transition-transform ${
                  showLocationPicker ? 'rotate-180' : ''
                }`}
              />
            </button>

            {/* LOCATION PICKER */}
            {showLocationPicker && (
              <LocationPicker
                areas={areas.data ?? []}
                value={area?.id}
                onSelect={(value) => {
                  changeQuery('')
                  changeArea(value)
                  setShowLocationPicker(false)
                }}
              />
            )}
                    </div>
        }
      />}
      {activeDetail && <div className="explore-detail-slot">
        <PlaceDetailPanel key={activeDetail.id} placement="inline"
          selection={{ placeId: activeDetail.id, name: activeDetail.name, place: activeDetail }} onClose={() => setDetail(null)} />
      </div>}
      <button type="button" className="explore-mobile-toggle" onClick={() => setMobileMap((value) => !value)}>
        {mobileMap ? <List size={17} /> : <Map size={17} />}{mobileMap ? 'Show places' : 'Show map'}
      </button>

      {/* =========================================================
          SAVE TO TRIP MODAL
      ========================================================== */}

      {savePlace && saved.userId && (
        <SaveToTripModal
          place={savePlace}
          onClose={() => setSavePlace(null)}
          onSave={(trip) => {
            showToast(`${savePlace.name} saved to ${trip.name}`)
            setSavePlace(null)
          }}
        />
      )}

      {/* =========================================================
          TOASTS
      ========================================================== */}

      <div className="pointer-events-none fixed bottom-6 left-1/2 z-[100] flex -translate-x-1/2 flex-col gap-2">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className="flex items-center gap-3 rounded-full bg-neutral-950 px-5 py-3 text-sm font-medium text-white shadow-2xl"
          >
            <span className="grid h-5 w-5 place-items-center rounded-full bg-white text-black">
              <Check size={13} strokeWidth={3} />
            </span>

            {toast.message}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ===============================================================
   LOCATION PICKER
================================================================ */

function LocationPicker({ areas, value, onSelect }: {
  areas: { id: string; name: string }[]
  value?: string
  onSelect: (id: string) => void
}) {
  const [search, setSearch] = useState('')
  const [error, setError] = useState('')
  const selected = areas.find((area) => area.id === value)
  const matches = areas.filter((area) => normalizeMapSearch(area.name).includes(normalizeMapSearch(search.trim())))
  function locate() {
    const failed = () => setError('Could not determine your location. Select an area below.')
    if (!navigator.geolocation) return failed()
    navigator.geolocation.getCurrentPosition(({ coords }) => {
      const nearest = areas.flatMap((area) => {
        const view = getDestinationView(area.name)
        if (!view) return []
        const [lon, lat] = view.center
        return [{ area, distance: Math.hypot(lat - coords.latitude, (lon - coords.longitude) * Math.cos(coords.latitude * Math.PI / 180)) }]
      }).sort((a, b) => a.distance - b.distance)[0]
      if (nearest) onSelect(nearest.area.id)
      else failed()
    }, failed)
  }

  return (
    <div className="absolute left-0 top-[48px] z-50 w-[460px] max-w-[calc(100cqw-44px)] max-h-[min(65vh,calc(100dvh-200px))] overflow-y-auto rounded-2xl border border-neutral-200 bg-white p-4 shadow-[0_12px_40px_rgba(0,0,0,0.14)]">
      {/* INPUT */}
      <div className="relative mb-4">
        <input
          autoFocus
          value={search}
          placeholder={selected?.name}
          aria-label="Search locations"
          onChange={(event) => setSearch(event.target.value)}
          className="h-[44px] w-full rounded-full border border-neutral-900 px-4 pr-11 text-[15px] font-medium outline-none"
        />

        <button aria-label="Clear location search" onClick={() => setSearch('')} className="absolute right-2 top-1/2 grid h-7 w-7 -translate-y-1/2 place-items-center rounded-full bg-neutral-200 text-neutral-500">
          <X size={15} />
        </button>
      </div>

      {/* CURRENT LOCATION */}
      <button onClick={locate} className="mb-4 flex w-full items-center gap-3 rounded-xl px-2 py-2.5 text-left transition hover:bg-neutral-50">
        <span className="grid h-11 w-11 place-items-center rounded-xl bg-neutral-100">
          <MapPin size={20} />
        </span>

        <span className="text-[15px] font-semibold">
          Use current location
        </span>
      </button>

      <p className="mb-2 px-2 text-xs font-medium text-neutral-400">
        Locations
      </p>

      {error && <p role="alert">{error}</p>}
      <div className="space-y-1">
        {matches.map((item) => (
          <button
            key={item.id}
            onClick={() => onSelect(item.id)}
            className={`flex w-full items-center gap-3 rounded-xl px-2 py-2 text-left transition hover:bg-neutral-50 ${
              item.id === value ? 'bg-neutral-50' : ''
            }`}
          >
            <span className="grid h-11 w-11 place-items-center rounded-xl bg-neutral-100"><MapPin size={20} /></span>

            <span className="min-w-0">
              <span className="block truncate text-[15px] font-semibold text-neutral-900">
                {item.name}
              </span>
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}

/* ===============================================================
   SAVE TO TRIP MODAL
================================================================ */

function SaveToTripModal({
  place,
  onClose,
  onSave,
}: {
  place: { id: string; name: string }
  onClose: () => void
  onSave: (trip: Trip) => void
}) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const { data: trips = [], isLoading, isError } = useTrips()
  const save = useMutation({
    mutationFn: (trip: Trip) => addTripIdea(trip.id, place),
    onSuccess: (_, trip) => {
      for (const key of ['trip-workspace', 'saved-trip', 'trip-map']) {
        void client.invalidateQueries({ queryKey: [key, trip.id] })
      }
      onSave(trip)
    },
  })
  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center bg-black/45 p-5 backdrop-blur-[2px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose()
        }
      }}
    >
      <div className="w-full max-w-[620px] overflow-hidden rounded-[24px] bg-white shadow-2xl">
        {/* HEADER */}
        <div className="relative flex h-[74px] items-center justify-center border-b border-neutral-100">
          <button
            onClick={onClose}
            className="absolute left-5 grid h-9 w-9 place-items-center transition hover:bg-neutral-100"
          >
            <X size={21} />
          </button>

          <h2 className="text-[21px] font-semibold">Save to trip</h2>
        </div>

        <div className="px-6 py-6">
          <p className="mb-4 text-sm text-neutral-500">
            Save <span className="font-semibold text-neutral-900">{place.name}</span>{' '}
            to one of your trips
          </p>

          {isLoading && <p>Loading trips…</p>}
          {isError && <p role="alert">Could not load trips.</p>}
          {save.isError && <p role="alert">Could not save this place. Please try again.</p>}
          <div className="max-h-[45vh] space-y-2 overflow-y-auto">
            {trips.map((trip) => (
              <button
                key={trip.id}
                disabled={save.isPending}
                onClick={() => save.mutate(trip)}
                className="group flex w-full items-center gap-4 rounded-2xl p-3 text-left transition hover:bg-neutral-50"
              >
                <span className="h-[68px] w-[68px] shrink-0 overflow-hidden rounded-xl bg-emerald-50 text-emerald-700">
                  <CardCover
                    trip={trip}
                    className="h-full w-full object-cover"
                    fallback={<span className="grid h-full w-full place-items-center"><MapPin size={22} aria-hidden="true" /></span>}
                  />
                </span>

                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[16px] font-semibold text-neutral-900">
                    {trip.name}
                  </span>

                  <span className="mt-1 block truncate text-sm text-neutral-500">
                    {[trip.destination, trip.duration].filter(Boolean).join(' · ')}
                  </span>
                </span>

                <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-neutral-300 transition group-hover:border-black group-hover:bg-black group-hover:text-white">
                  <Plus size={19} />
                </span>
              </button>
            ))}
          </div>

          {/* CREATE TRIP */}
          <button
            onClick={() => {
              onClose()
              navigate('/chats?newTrip=1')
            }}
            className="mt-5 flex w-full items-center gap-4 rounded-2xl p-3 text-left transition hover:bg-neutral-50"
          >
            <span className="grid h-[52px] w-[52px] place-items-center rounded-full bg-black text-white">
              <Plus size={25} />
            </span>

            <span className="text-[16px] font-semibold">
              Create a trip
            </span>
          </button>
        </div>
      </div>
    </div>
  )
}
