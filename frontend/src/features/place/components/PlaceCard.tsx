import { MapPin } from 'lucide-react'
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
  return <article onClick={onOpenDetails ? (event) => {
    if (!(event.target as HTMLElement).closest('button, a')) onOpenDetails()
  } : undefined} className={`overflow-hidden rounded-2xl border bg-white ${onOpenDetails ? 'cursor-pointer' : ''} ${selected ? 'border-[#087f8c] ring-2 ring-[#087f8c]/15' : 'border-neutral-200'}`}>
    <div className="relative">
      {place.image
        ? <img src={place.image} alt="" className="h-52 w-full object-cover" />
        : <div className="grid h-52 place-content-center gap-2 bg-[#eef3f2] text-center text-sm text-[#5a6e78]"><MapPin className="mx-auto" size={28} /><span>Chưa có ảnh</span></div>}
      <div className="absolute right-3 top-3 flex gap-2">
        {onToggleSaved && <button aria-label={saved ? 'Remove from saved' : 'Save place'} disabled={saving} aria-pressed={saved} onClick={onToggleSaved} className="grid h-9 w-9 place-items-center rounded-full bg-white text-lg shadow">{saved ? '♥' : '♡'}</button>}
        {onAddToTrip && <button aria-label="Add to trip" onClick={onAddToTrip} className="grid h-9 w-9 place-items-center rounded-full bg-white text-lg shadow">＋</button>}
      </div>
      {place.mapPlace?.image?.attribution && <p className="bg-neutral-50 px-3 py-1 text-[10px] text-neutral-500">{place.mapPlace.image.attribution}</p>}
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
      {place.mentions && <p className="mt-3 text-xs text-neutral-500">{place.mentions}</p>}
    </div>
  </article>
}
