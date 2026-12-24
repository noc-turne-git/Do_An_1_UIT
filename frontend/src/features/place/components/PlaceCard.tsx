import { useId, useRef, useState } from 'react'
import { BookmarkMinus, MapPin } from 'lucide-react'
import { hasCoordinates } from '../../map/model'
import type { Place } from '../types'

export function PlaceCard({ place, saved, saving, onToggleSaved, onAddToTrip, onSelect, selected, onOpenDetails }: {
  place: Place
  saved?: boolean
  saving?: boolean
  onToggleSaved?: () => void
  onAddToTrip?: () => void
  onSelect?: () => void
  selected?: boolean
  onOpenDetails?: () => void
}) {
  const removeDialog = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const descriptionId = useId()
  const [failedImage, setFailedImage] = useState<string>()
  const hasImage = place.image && place.image !== failedImage

  function handleSaveClick() {
    if (saved) removeDialog.current?.showModal()
    else onToggleSaved?.()
  }

  return <article onClick={onOpenDetails ? (event) => {
    if (!(event.target as HTMLElement).closest('button, a, dialog')) onOpenDetails()
  } : undefined} className={`overflow-hidden rounded-2xl border bg-white ${onOpenDetails ? 'cursor-pointer' : ''} ${selected ? 'border-[#087f8c] ring-2 ring-[#087f8c]/15' : 'border-neutral-200'}`}>
    <div className="relative">
      {hasImage
        ? <img src={place.image} alt="" onError={() => setFailedImage(place.image)} className="h-52 w-full object-cover" />
        : <div className="grid h-52 place-content-center gap-2 bg-[#eef3f2] text-center text-sm text-[#5a6e78]"><MapPin className="mx-auto" size={28} /><span>Chưa có ảnh</span></div>}
      <div className="absolute right-3 top-3 flex gap-2">
        {onToggleSaved && <button type="button" aria-label={saved ? 'Remove from saved' : 'Save place'} aria-haspopup={saved ? 'dialog' : undefined} disabled={saving} aria-pressed={saved} onClick={handleSaveClick} className="grid h-9 w-9 place-items-center rounded-full bg-white text-lg shadow">{saved ? '♥' : '♡'}</button>}
        {onAddToTrip && <button aria-label="Add to trip" onClick={onAddToTrip} className="grid h-9 w-9 place-items-center rounded-full bg-white text-lg shadow">＋</button>}
      </div>
      {hasImage && place.mapPlace?.image?.attribution && <p className="bg-neutral-50 px-3 py-1 text-[10px] text-neutral-500">{place.mapPlace.image.attribution}</p>}
    </div>
    <div className="p-4">
      <div className="flex justify-between gap-2">
        <h3 className="min-w-0 truncate font-semibold">{onOpenDetails
          ? <button type="button" onClick={onOpenDetails} aria-label={`View details for ${place.name}`} aria-haspopup="dialog" className="cursor-pointer text-left hover:text-[#087f8c]">{place.name}</button>
          : onSelect
          ? <button type="button" onClick={onSelect} aria-pressed={selected} aria-label={`Show ${place.name} on map`} className="cursor-pointer text-left hover:text-[#087f8c]">{place.name}</button>
          : place.name}</h3>
        {place.rating && <span className="shrink-0 text-sm">★ {place.rating}</span>}
      </div>
      <p className="mt-1 text-sm text-neutral-500">{place.category}{place.location && ` · ${place.location}`}</p>
      {place.mapPlace && !hasCoordinates(place.mapPlace) && <p className="mt-2 text-xs text-neutral-500">Chưa có tọa độ trên bản đồ</p>}
      {saved && place.savedNote && <p className="mt-3 whitespace-pre-wrap break-words text-xs text-neutral-500">{place.savedNote}</p>}
      {place.mentions && <p className="mt-3 text-xs text-neutral-500">{place.mentions}</p>}
    </div>
    {saved && onToggleSaved && (
      <dialog ref={removeDialog} aria-labelledby={titleId} aria-describedby={descriptionId} onClick={(event) => event.stopPropagation()}
        className="fixed inset-0 m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md overflow-auto rounded-3xl border border-neutral-200 bg-white p-0 text-neutral-950 shadow-2xl backdrop:bg-slate-950/45 backdrop:backdrop-blur-[2px]"
      >
        <div className="p-5 sm:p-7">
          <div className="mb-4 grid h-11 w-11 place-items-center rounded-2xl bg-rose-50 text-rose-700">
            <BookmarkMinus size={22} aria-hidden="true" />
          </div>
          <h2 id={titleId} className="text-xl font-semibold tracking-tight">Remove from saved places?</h2>
          <p id={descriptionId} className="mt-2 break-words text-sm leading-relaxed text-neutral-600">
            <span className="font-medium text-neutral-900">{place.name}</span> and any saved note will be removed from your account’s Saved Places.
          </p>
          <div className="mt-6 flex flex-wrap justify-end gap-2">
            <button type="button" onClick={() => removeDialog.current?.close()}
              className="rounded-full border border-neutral-200 px-4 py-2 text-sm font-medium hover:bg-neutral-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-700">
              Keep place
            </button>
            <button type="button" disabled={saving} onClick={() => {
              removeDialog.current?.close()
              onToggleSaved()
            }} className="rounded-full bg-rose-700 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-700 disabled:opacity-50">
              Remove place
            </button>
          </div>
        </div>
      </dialog>
    )}
  </article>
}
