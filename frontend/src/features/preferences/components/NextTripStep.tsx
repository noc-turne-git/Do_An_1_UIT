import { useEffect, useRef, useState } from 'react'
import { WhereModal } from './WhereModal'
import { WhenModal } from './WhenModal'
import { WhoModal } from './WhoModal'
import { Sparkles } from 'lucide-react'

export type NextTripPreferences = {
  hasTrip: boolean | null
  description: string
  destination: string
  destinations?: string[]
  dateMode?: 'dates' | 'flexible'
  flexibleDays?: number
  flexibleMonths?: string[]
  startDate: string
  endDate: string
  adults: number
  children: number
  infants?: number
  pets?: number
}

export function NextTripStep({ value, onChange }: { value: NextTripPreferences; onChange: (value: NextTripPreferences) => void }) {
  const headingRef = useRef<HTMLHeadingElement>(null)
  const [whereOpen, setWhereOpen] = useState(false)
  const [whenOpen, setWhenOpen] = useState(false)
  const [whoOpen, setWhoOpen] = useState(false)
  const travelerCount = value.adults + value.children + (value.infants ?? 0)
  useEffect(() => { headingRef.current?.focus() }, [])
  function update(changes: Partial<NextTripPreferences>) { onChange({ ...value, ...changes }) }

  return (
    <div className="personality-content next-trip-content">
      <div className="onboarding-logo" aria-hidden="true"><Sparkles size={30} fill="currentColor" /></div>
      <h1 id="onboarding-title" ref={headingRef} tabIndex={-1}>Bạn đã có dự định cho chuyến đi tiếp theo chưa?</h1>
      <div className="next-trip-choices" role="group" aria-label="Bạn đã có dự định cho chuyến đi tiếp theo chưa?">
        <button type="button" aria-pressed={value.hasTrip === true} onClick={() => update({ hasTrip: true })}>Có</button>
        <button type="button" aria-pressed={value.hasTrip === false} onClick={() => update({ hasTrip: false })}>Chưa</button>
      </div>
      {value.hasTrip === true && <div className="next-trip-details">
        <label className="sr-only" htmlFor="next-trip-description">Mô tả chuyến đi</label>
        <textarea id="next-trip-description" maxLength={2000} rows={4} placeholder="Ví dụ, đến nơi có khí hậu ấm áp cùng 3 trẻ nhỏ" value={value.description} onChange={(event) => update({ description: event.target.value })} aria-describedby="next-trip-count" />
        <p id="next-trip-count" className="next-trip-count">{value.description.length}/2000</p>
        <p className="next-trip-hint">Chia sẻ những thông tin bạn đã có.</p>
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhereOpen(true)}><strong>Điểm đến</strong><span>{value.destination.trim() || 'Chọn điểm đến'}</span></button>
        {whereOpen && <WhereModal locations={value.destinations ?? (value.destination.trim() ? [value.destination.trim()] : [])} onClose={() => setWhereOpen(false)} onSave={(locations) => {
          update({ destinations: locations, destination: locations.join(', ') })
          setWhereOpen(false)
        }} />}
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhenOpen(true)}><strong>Thời gian</strong><span>{value.dateMode === 'flexible' ? `${value.flexibleDays ?? 5} ngày · ${value.flexibleMonths?.length ? value.flexibleMonths.join(', ') : 'Bất kỳ lúc nào'}` : value.startDate ? `${value.startDate} – ${value.endDate}` : 'Chọn ngày'}</span></button>
        {whenOpen && <WhenModal value={value} onClose={() => setWhenOpen(false)} onSave={(dates) => {
          update(dates)
          setWhenOpen(false)
        }} />}
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhoOpen(true)}><strong>Người đi cùng</strong><span>{travelerCount ? `${travelerCount} ${'người'}${value.pets ? `, ${value.pets} ${'thú cưng'}` : ''}` : 'Thêm người đi cùng'}</span></button>
        {whoOpen && <WhoModal value={{ adults: value.adults, children: value.children, infants: value.infants ?? 0, pets: value.pets ?? 0 }} onClose={() => setWhoOpen(false)} onSave={(travelers) => {
          update(travelers)
          setWhoOpen(false)
        }} />}
      </div>}
    </div>
  )
}
