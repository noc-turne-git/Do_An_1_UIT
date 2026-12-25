import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { Clock, ExternalLink, MapPin, Star, Wallet, X } from 'lucide-react'
import { fetchPlaceDetail } from '../services/mapPlaceService'
import { catalogToPlace, placeAddressParts } from '../services/catalogAdapters'
import type { Place } from '../types'
import './PlaceDetailPanel.css'

export type PlaceDetailSelection = {
  placeId?: string | null
  name: string
  image?: string
  location?: string
  details?: string
  visit?: string
  place?: Place
}

export function PlaceDetailPanel({ selection, onClose, loadPlaceDetail, placement = 'viewport' }: {
  selection: PlaceDetailSelection
  onClose: () => void
  loadPlaceDetail?: typeof fetchPlaceDetail
  placement?: 'viewport' | 'inline'
}) {
  const titleId = useId()
  const closeRef = useRef<HTMLButtonElement>(null)
  const [closing, setClosing] = useState(false)
  const [failedImage, setFailedImage] = useState<string>()
  const query = useQuery({
    queryKey: loadPlaceDetail ? ['place-detail', 'api', selection.placeId] : ['place-detail', selection.placeId],
    queryFn: ({ signal }) => (loadPlaceDetail ?? fetchPlaceDetail)(selection.placeId!, signal),
    enabled: Boolean(selection.placeId),
    staleTime: 5 * 60_000,
    retry: false,
  })
  const place = query.data ? catalogToPlace(query.data) : selection.place
  const map = place?.mapPlace
  const name = place?.name ?? selection.name
  const image = place?.image || selection.image
  const address = place?.location || selection.location
  const addressParts = placeAddressParts(address)
  const mapQuery = map?.latitude != null && map.longitude != null
    ? `${map.latitude},${map.longitude}` : [name, address].filter(Boolean).join(', ')

  useEffect(() => {
    const previous = document.activeElement
    closeRef.current?.focus({ preventScroll: true })
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])

  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setClosing(true)
      }
    }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [])

  useEffect(() => {
    if (!closing) return
    // Also finish when animation events are unavailable or interrupted.
    const timer = window.setTimeout(onClose, 240)
    return () => window.clearTimeout(timer)
  }, [closing, onClose])

  const fullscreen = document.fullscreenElement
  const inline = placement === 'inline' && !fullscreen
  const panel = (
    <aside role="dialog" aria-labelledby={titleId} className={`place-detail-panel z-[80] flex w-full flex-col bg-white ${inline
      ? 'h-full min-h-0'
      : 'fixed inset-y-0 right-0 border-l border-neutral-200 shadow-[-16px_0_48px_-20px_rgba(0,0,0,0.25)] md:w-1/2 md:rounded-l-3xl'}`}
      data-closing={closing} onAnimationEnd={(event) => {
        if (event.target === event.currentTarget && closing) onClose()
      }}>
      <header className="flex min-h-18 shrink-0 items-center gap-4 border-b border-neutral-100 px-5 py-4 sm:px-8">
        <button ref={closeRef} type="button" aria-label="Close place details" onClick={() => setClosing(true)}
          className="grid h-10 w-10 shrink-0 cursor-pointer place-items-center rounded-full border border-neutral-200 text-neutral-600 transition hover:bg-neutral-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900"><X size={20} /></button>
        <p className="text-sm font-semibold text-neutral-900">Place details</p>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-6 sm:px-8">
        {image && image !== failedImage ? <img src={image} alt={name} onError={() => setFailedImage(image)} className="mb-6 aspect-[16/9] w-full rounded-2xl object-cover" />
          : <div className="mb-6 grid aspect-[16/9] w-full place-content-center gap-3 rounded-2xl bg-neutral-100 text-center text-sm text-neutral-400"><MapPin className="mx-auto" size={32} /><span>No photo available</span></div>}
        {image !== failedImage && map?.image?.attribution && <p className="-mt-4 mb-5 text-xs text-neutral-500">{map.image.attribution}</p>}
        {place?.category && <p className="mb-2 text-xs font-medium uppercase tracking-wider text-neutral-500">{place.category}</p>}
        <h2 id={titleId} className="break-words text-3xl font-semibold tracking-tight text-neutral-950">{name}</h2>
        {place?.rating && <p className="mt-3 flex items-center gap-2 text-sm text-neutral-700"><Star size={16} className="fill-amber-400 text-amber-400" />{place.rating}{map?.reviewCount != null && <span className="text-neutral-500">({map.reviewCount.toLocaleString()} reviews)</span>}</p>}
        <dl className="mt-6 divide-y divide-neutral-100 rounded-2xl border border-neutral-200 px-5">
          <div className="py-4"><dt className="mb-1.5 flex items-center gap-2 text-sm font-semibold"><MapPin size={16} />Address</dt><dd className="text-sm leading-6 text-neutral-500">
            {address ? <>
              {addressParts.houseNumber && <p><span className="font-medium text-neutral-700">House number:</span> {addressParts.houseNumber}</p>}
              {addressParts.street && <p><span className="font-medium text-neutral-700">Street:</span> {addressParts.street}</p>}
              <p className={addressParts.houseNumber && addressParts.street ? 'mt-1 whitespace-pre-wrap' : 'whitespace-pre-wrap'}>{address}</p>
              {!addressParts.houseNumber && <p className="mt-1 text-xs text-neutral-400">Specific house number is not available in the catalog.</p>}
            </> : 'Address unavailable'}
          </dd></div>
          <div className="py-4"><dt className="mb-1.5 flex items-center gap-2 text-sm font-semibold"><Clock size={16} />Opening hours</dt><dd className="whitespace-pre-wrap text-sm leading-6 text-neutral-500">{map?.openingHours || 'Opening hours unavailable'}</dd></div>
          <div className="py-4"><dt className="mb-1.5 flex items-center gap-2 text-sm font-semibold"><Wallet size={16} />Price</dt><dd className="text-sm leading-6 text-neutral-500">{map?.cost || 'Price unavailable'}</dd></div>
        </dl>
        {query.data?.description && <section className="mt-6"><h3 className="font-semibold">About this place</h3><p className="mt-2 whitespace-pre-wrap text-sm leading-7 text-neutral-600">{query.data.description}</p></section>}
        {(selection.visit || selection.details) && <section className="mt-6 rounded-2xl bg-neutral-50 p-5"><h3 className="text-sm font-semibold">In your itinerary</h3>{selection.visit && <p className="mt-2 text-sm text-neutral-600">{selection.visit}</p>}{selection.details && <p className="mt-2 text-sm text-neutral-500">{selection.details}</p>}</section>}
        {query.isFetching && <p role="status" className="mt-5 text-sm text-neutral-500">Loading place details…</p>}
        {query.isError && <div role="alert" className="mt-5 text-sm text-neutral-500">Could not load additional details. <button type="button" onClick={() => void query.refetch()} className="font-medium text-neutral-900 underline">Retry</button></div>}
        {selection.placeId && query.isSuccess && !query.data && <p className="mt-5 text-sm text-neutral-500">No additional details available for this place.</p>}
        {map?.sourceLabel && <p className="mt-5 text-xs text-neutral-400">{map.sourceLabel}</p>}
        <a href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(mapQuery)}`} target="_blank" rel="noreferrer" className="mt-6 inline-flex items-center gap-2 rounded-full border border-neutral-200 px-5 py-3 text-sm font-medium text-neutral-700 transition hover:bg-neutral-50">Open in Google Maps<ExternalLink size={15} /></a>
      </div>
    </aside>
  )
  return inline ? panel : createPortal(panel, fullscreen ?? document.body)
}
