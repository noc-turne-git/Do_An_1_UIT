import { useState } from 'react'
import { ArrowUpRight, Compass, MapPin, Star, Wallet } from 'lucide-react'
import type { SearchPresentation } from '../services/chatApi'
import { catalogImage } from '../../place/services/catalogAdapters'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'
import { fetchCatalogPlaceDetail } from '../../place/services/placeService'
import { ChatMarkdown } from './ChatMarkdown'

function SearchPhoto({ photos, name }: { photos: SearchPresentation['items'][number]['place']['photos']; name: string }) {
  const photo = catalogImage(photos)
  const [failed, setFailed] = useState<string>()
  return <>
    {photo && photo.url !== failed
      ? <img src={photo.url} alt={name} loading="lazy" decoding="async" referrerPolicy="no-referrer"
        onError={() => setFailed(photo.url)} className="aspect-[2/1] w-full object-cover transition-transform duration-300 group-hover:scale-[1.02]" />
      : <div role="img" aria-label={`Chưa có ảnh ${name}`} className="grid aspect-[2/1] w-full place-items-center bg-[#eff5ed] text-[#588065]">
        <Compass size={32} strokeWidth={1.2} aria-hidden="true" />
      </div>}
    {photo?.attribution && <span className="block px-4 pt-2 text-[10px] leading-4 text-[#617363]">Ảnh: {photo.attribution}</span>}
  </>
}

export function ChatSearchResults({ results }: { results: SearchPresentation }) {
  const [selection, setSelection] = useState<PlaceDetailSelection | null>(null)
  return <section aria-label="Địa điểm tìm được" className="ml-11 min-w-0 space-y-4 text-[#203a2b]">
    {results.items.length > 0 && <ol className="grid list-none grid-cols-1 gap-3 p-0 sm:grid-cols-2">
      {results.items.map(({ place, price_label, category_label, distance_km }, index) => <li key={place.place_id} className="min-w-0">
        <button type="button" aria-label={`Xem chi tiết ${place.name}`} onClick={() => setSelection({
          placeId: place.place_id, name: place.name, image: catalogImage(place.photos)?.url, location: place.address ?? undefined,
        })} className="group flex h-full w-full cursor-pointer flex-col overflow-hidden rounded-2xl border border-[#dce7dc] bg-white text-left shadow-[0_5px_20px_#24452b0a] transition-shadow hover:shadow-md focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#32613b]">
          <div className="w-full overflow-hidden"><SearchPhoto photos={place.photos} name={place.name} /></div>
          <div className="flex w-full flex-1 flex-col gap-2.5 p-4">
            <div className="flex items-center justify-between gap-2 text-xs text-[#617363]">
              <span>{category_label ?? 'Địa điểm'} · {index + 1}</span>
              {place.rating != null && <span className="inline-flex items-center gap-1"><Star size={12} aria-hidden="true" />
                {place.rating}/5{place.rating_count != null ? ` (${place.rating_count.toLocaleString('vi-VN')})` : ''}</span>}
            </div>
            <h3 className="text-base leading-snug font-semibold [overflow-wrap:anywhere]">{place.name}</h3>
            {place.address && <p className="flex items-start gap-1.5 text-xs leading-5 text-[#617363]"><MapPin size={14} className="mt-0.5 shrink-0" aria-hidden="true" />{place.address}</p>}
            {place.description && <p className="line-clamp-3 text-sm leading-6 text-[#526454]">{place.description}</p>}
            <p className="mt-auto flex items-start gap-1.5 text-sm font-medium"><Wallet size={15} className="mt-0.5 shrink-0" aria-hidden="true" />{price_label}</p>
            {distance_km != null && <p className="text-xs text-[#617363]">Cách khoảng {distance_km < 1
              ? `${Math.round(distance_km * 1000)} m` : `${Number(distance_km.toFixed(1)).toLocaleString('vi-VN')} km`} · đường chim bay</p>}
            {place.business_status === 'CLOSED_TEMPORARILY' && <p className="text-xs text-amber-800">Đang tạm đóng cửa</p>}
            <span className="flex items-center gap-1 border-t border-[#e8eee7] pt-2.5 text-xs font-semibold text-[#32613b]">Xem chi tiết<ArrowUpRight size={14} aria-hidden="true" /></span>
          </div>
        </button>
      </li>)}
    </ol>}
    {results.conclusion && <div className="rounded-xl border border-[#dce7dc] bg-[#f5f8f4] p-4 text-sm leading-6"><ChatMarkdown content={results.conclusion} /></div>}
    {selection && <PlaceDetailPanel key={selection.placeId} selection={selection} loadPlaceDetail={fetchCatalogPlaceDetail} onClose={() => setSelection(null)} />}
  </section>
}
