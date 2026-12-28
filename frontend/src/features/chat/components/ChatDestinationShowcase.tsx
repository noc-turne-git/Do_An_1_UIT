import { useState } from 'react'
import { ArrowUpRight, CalendarDays, Compass, ExternalLink, MapPin, Star } from 'lucide-react'
import type { ChatDestinationOption, ChatQuestion, DestinationShowcase } from '../services/chatApi'
import { catalogImage, catalogPrice } from '../../place/services/catalogAdapters'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'
import { fetchCatalogPlaceDetail } from '../../place/services/placeService'
import { ChatMarkdown } from './ChatMarkdown'

function safeUrl(value?: string) {
  try {
    const url = new URL(value ?? '')
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : undefined
  } catch { return undefined }
}

function Photo({ url, alt, className }: { url?: string; alt: string; className: string }) {
  const [failedUrl, setFailedUrl] = useState<string>()
  return url && url !== failedUrl
    ? <img src={url} alt={alt} loading="lazy" decoding="async" referrerPolicy="no-referrer" className={className}
      onError={() => setFailedUrl(url)} />
    : <div role="img" aria-label={`Chưa có ảnh ${alt}`} className={`${className} grid place-items-center bg-[#eff5ed] text-[#588065]`}>
      <Compass size={32} strokeWidth={1.2} aria-hidden="true" />
    </div>
}

function dateLabel(value: string) { return value.split('-').reverse().join('/') }

export function ChatDestinationShowcase({ showcase, question, disabled, onSelect }: {
  showcase: DestinationShowcase; question?: ChatQuestion; disabled: boolean
  onSelect: (option: ChatDestinationOption) => void
}) {
  const [selection, setSelection] = useState<PlaceDetailSelection | null>(null)
  const current = question?.status === 'open' && question.kind === 'destination_choice'
    && question.question_id === showcase.question_id && question.episode_id === showcase.episode_id
  const content = showcase.content
  return (
    <section aria-label="Gợi ý trải nghiệm điểm đến" className="ml-11 min-w-0 space-y-4 text-[#203a2b]">
      <p className="flex items-start gap-2 text-xs leading-5 text-[#617363]">
        <CalendarDays size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
        {showcase.window_kind === 'reference' ? 'Sự kiện tham khảo, chưa gắn với ngày đi của bạn' : 'Sự kiện trong khoảng thời gian bạn quan tâm'}
        {' · '}{dateLabel(showcase.window_start)}–{dateLabel(showcase.window_end)}
      </p>
      {content.destinations.map((destination, index) => {
        const city = showcase.cities[destination.area_id]
        const option = current ? question.options.find((o) => o.option_id === destination.area_id) : undefined
        const places = destination.highlights.flatMap((highlight) => {
          const place = showcase.places.find((p) => p.place_id === highlight.place_id)
          return place ? [{ place, experience: highlight.experience }] : []
        })
        const cover = places.map(({ place }) => ({ image: catalogImage(place.photos), name: place.name })).find(({ image }) => image)
        const label = String.fromCharCode(65 + index)
        return <article key={destination.area_id} aria-label={`Gợi ý ${city}`}
          className="overflow-hidden rounded-2xl border border-[#dce7dc] bg-white shadow-[0_5px_20px_#24452b0a]">
          <div className="relative">
            <Photo url={cover?.image?.url} alt={cover?.name ?? city} className="aspect-[2.6/1] w-full object-cover" />
            <span className="absolute top-3 left-3 rounded-full bg-white px-3 py-1 text-xs font-semibold">{label}. {city}</span>
          </div>
          <div className="space-y-4 p-4 sm:p-5">
            {cover && <p className="text-[10px] leading-4 text-[#617363]">Ảnh {cover.name}{cover.image?.attribution ? ` · ${cover.image.attribution}` : ''}</p>}
            <h3 className="text-xl leading-snug font-semibold">{destination.headline}</h3>
            <ChatMarkdown content={destination.description} />
            <div className="rounded-xl bg-[#f5f8f4] p-3 text-sm leading-6"><ChatMarkdown content={destination.why_it_fits} /></div>
            <div>
              <h4 className="mb-2 flex items-center gap-2 text-sm font-semibold"><MapPin size={16} aria-hidden="true" /> Những nơi bạn có thể thích</h4>
              {places.length ? <div className="space-y-3">{places.map(({ place, experience }) => {
                const image = catalogImage(place.photos)
                const price = place.price ? catalogPrice({ ...place.price,
                  min: place.price.min ?? place.price.min_vnd, max: place.price.max ?? place.price.max_vnd }) : null
                return <div key={place.place_id} className="flex min-w-0 gap-3 rounded-xl border border-[#e8eee7] p-2.5">
                  <button type="button" aria-label={`Xem ${place.name}`} onClick={() => setSelection({
                    placeId: place.place_id, name: place.name, image: image?.url, location: place.address ?? undefined,
                  })} className="shrink-0 overflow-hidden rounded-lg focus-visible:outline-2 focus-visible:outline-[#32613b]">
                    <Photo url={image?.url} alt={place.name} className="h-20 w-20 object-cover sm:h-24 sm:w-24" />
                  </button>
                  <div className="min-w-0 text-sm">
                    <button type="button" className="text-left font-semibold hover:underline" onClick={() => setSelection({
                      placeId: place.place_id, name: place.name, image: image?.url, location: place.address ?? undefined,
                    })}>{place.name}</button>
                    {place.rating != null && <span className="mt-1 flex items-center gap-1 text-xs text-[#617363]"><Star size={12} aria-hidden="true" />{place.rating}/5 · đánh giá đã lưu</span>}
                    <ChatMarkdown content={experience} />
                    {price && <p className="mt-1 text-xs text-[#617363]">Giá tham khảo · {price}</p>}
                    {image?.attribution && <p className="mt-1 text-[10px] leading-4 text-[#617363]">Ảnh {image.attribution}</p>}
                  </div>
                </div>
              })}</div> : <p className="text-sm text-[#617363]">Chưa có địa điểm phù hợp trong danh mục.</p>}
            </div>
            <div>
              <h4 className="mb-2 flex items-center gap-2 text-sm font-semibold"><CalendarDays size={16} aria-hidden="true" /> Sự kiện đáng chú ý</h4>
              {destination.events.length ? destination.events.map((event, eventIndex) => {
                const source = showcase.sources.find((s) => s.source_id === event.source_id)
                const image = event.image_index != null ? source?.images[event.image_index] : undefined
                return <div key={`${event.source_id}-${eventIndex}`} className="mb-3 overflow-hidden rounded-xl border border-[#e8eee7]">
                  {image && <Photo url={safeUrl(image.url)} alt={event.name} className="max-h-56 w-full object-contain" />}
                  <div className="space-y-1.5 p-3 text-sm">
                    <p className="font-semibold">{event.name}</p>
                    <p className="text-xs text-[#617363]">{dateLabel(event.start_date)}–{dateLabel(event.end_date)} · {event.location}</p>
                    <ChatMarkdown content={event.experience} />
                    {source && safeUrl(source.url) && <a href={safeUrl(source.url)} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-medium text-[#32613b] underline">
                      {source.title}<ExternalLink size={12} aria-hidden="true" /></a>}
                    {source && <p className="text-[10px] text-[#617363]">Cập nhật {dateLabel(source.retrieved_at.slice(0, 10))} · Lịch có thể thay đổi</p>}
                  </div>
                </div>
              }) : <p className="text-sm text-[#617363]">Chưa tìm được sự kiện có lịch xác nhận trong khoảng này.</p>}
            </div>
            <ChatMarkdown content={destination.considerations} />
            {option && <button type="button" disabled={disabled} onClick={() => onSelect(option)}
              className="flex w-full items-center justify-center gap-2 rounded-xl border border-[#dce7dc] bg-[#eff5ed] px-4 py-3 text-sm font-semibold text-[#32613b] transition-colors hover:bg-[#e4eee1] disabled:opacity-60">
              Chọn {city}<ArrowUpRight size={16} aria-hidden="true" />
            </button>}
          </div>
        </article>
      })}
      {content.comparison.length > 0 && <div className="overflow-x-auto rounded-xl border border-[#dce7dc]">
        <table className="w-full text-left text-xs leading-5"><caption className="p-3 text-left text-sm font-semibold">So sánh theo nhu cầu của bạn</caption>
          <thead className="bg-[#eff5ed]"><tr><th className="p-3">Tiêu chí</th>{content.destinations.map((d) => <th className="p-3" key={d.area_id}>{showcase.cities[d.area_id]}</th>)}</tr></thead>
          <tbody>{content.comparison.map((row, i) => <tr key={i} className="border-t border-[#e8eee7]"><th className="p-3 font-medium">{row.criterion}</th>
            {content.destinations.map((d) => <td className="p-3" key={d.area_id}>{row.values.find((v) => v.area_id === d.area_id)?.text}</td>)}
          </tr>)}</tbody>
        </table>
      </div>}
      <ChatMarkdown content={content.recommendation} />
      <ChatMarkdown content={content.follow_up_question} />
      {showcase.warnings.map((warning, i) => <p key={i} className="text-xs leading-5 text-[#617363]">{warning}</p>)}
      {selection && <PlaceDetailPanel key={selection.placeId} selection={selection} loadPlaceDetail={fetchCatalogPlaceDetail} onClose={() => setSelection(null)} />}
    </section>
  )
}
