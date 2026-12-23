import { useEffect, useId, useRef, useState } from 'react'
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

export function NextTripStep({ value, onChange, language = 'vi', compact = false }: {
  value: NextTripPreferences; onChange: (value: NextTripPreferences) => void; language?: 'vi' | 'en'; compact?: boolean
}) {
  const copy = language === 'en' ? {
    question: "Do you have plans for your next trip?",
    yes: "Yes",
    no: "Not yet",
    description: "Trip description",
    hint: "Share any details you already know.",
    destination: "Destination",
    dates: "Dates",
    travelers: "Travelers",
    example: "For example, somewhere warm with three young children",
  } : {
    question: "Bạn đã có dự định cho chuyến đi tiếp theo chưa?",
    yes: "Có",
    no: "Chưa",
    description: "Mô tả chuyến đi",
    hint: "Chia sẻ những thông tin bạn đã có.",
    destination: "Điểm đến",
    dates: "Thời gian",
    travelers: "Người đi cùng",
    example: "Ví dụ, đến nơi có khí hậu ấm áp cùng 3 trẻ nhỏ",
  }
  const headingRef = useRef<HTMLHeadingElement>(null)
  const descriptionId = useId()
  const descriptionCountId = `${descriptionId}-count`
  const [whereOpen, setWhereOpen] = useState(false)
  const [whenOpen, setWhenOpen] = useState(false)
  const [whoOpen, setWhoOpen] = useState(false)
  const travelerCount = value.adults + value.children + (value.infants ?? 0)
  useEffect(() => { headingRef.current?.focus() }, [])
  function update(changes: Partial<NextTripPreferences>) { onChange({ ...value, ...changes }) }

  return (
    <div className={compact ? 'next-trip-inline' : 'personality-content next-trip-content'}>
      {!compact && <div className="onboarding-logo" aria-hidden="true"><Sparkles size={30} fill="currentColor" /></div>}
      <div className={compact ? 'next-trip-inline-question' : undefined}>
        {compact
          ? <h2 ref={headingRef} tabIndex={-1}>{copy.question}</h2>
          : <h1 id="onboarding-title" ref={headingRef} tabIndex={-1}>{copy.question}</h1>}
        <div className="next-trip-choices" role="group" aria-label={copy.question}>
          <button type="button" aria-pressed={value.hasTrip === true} onClick={() => update({ hasTrip: true })}>{copy.yes}</button>
          <button type="button" aria-pressed={value.hasTrip === false} onClick={() => update({ hasTrip: false })}>{copy.no}</button>
        </div>
      </div>
      {value.hasTrip === true && <div className="next-trip-details">
        <label className="sr-only" htmlFor={descriptionId}>{copy.description}</label>
        <textarea id={descriptionId} maxLength={2000} rows={compact ? 3 : 4} placeholder={copy.example} value={value.description} onChange={(event) => update({ description: event.target.value })} aria-describedby={descriptionCountId} />
        <p id={descriptionCountId} className="next-trip-count">{value.description.length}/2000</p>
        {!compact && <p className="next-trip-hint">{copy.hint}</p>}
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhereOpen(true)}><strong>{copy.destination}</strong><span>{value.destination.trim() || (language === 'en' ? 'Choose a destination' : 'Chọn điểm đến')}</span></button>
        {whereOpen && <WhereModal language={language} locations={value.destinations ?? (value.destination.trim() ? [value.destination.trim()] : [])} onClose={() => setWhereOpen(false)} onSave={(locations) => {
          update({ destinations: locations, destination: locations.join(', ') })
          setWhereOpen(false)
        }} />}
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhenOpen(true)}><strong>{copy.dates}</strong><span>{value.dateMode === 'flexible' ? `${value.flexibleDays ?? 5} ${language === 'en' ? (value.flexibleDays === 1 ? 'day' : 'days') : 'ngày'} · ${value.flexibleMonths?.length ? value.flexibleMonths.join(', ') : (language === 'en' ? 'Anytime' : 'Bất kỳ lúc nào')}` : value.startDate ? `${value.startDate} – ${value.endDate}` : (language === 'en' ? 'Choose dates' : 'Chọn ngày')}</span></button>
        {whenOpen && <WhenModal language={language} value={value} onClose={() => setWhenOpen(false)} onSave={(dates) => {
          update(dates)
          setWhenOpen(false)
        }} />}
        <button type="button" className="next-trip-field next-trip-where-trigger" aria-haspopup="dialog" onClick={() => setWhoOpen(true)}><strong>{copy.travelers}</strong><span>{travelerCount ? `${travelerCount} ${language === 'en' ? (travelerCount === 1 ? 'traveler' : 'travelers') : 'người'}${value.pets ? `, ${value.pets} ${language === 'en' ? (value.pets === 1 ? 'pet' : 'pets') : 'thú cưng'}` : ''}` : (language === 'en' ? 'Add travelers' : 'Thêm người đi cùng')}</span></button>
        {whoOpen && <WhoModal language={language} value={{ adults: value.adults, children: value.children, infants: value.infants ?? 0, pets: value.pets ?? 0 }} onClose={() => setWhoOpen(false)} onSave={(travelers) => {
          update(travelers)
          setWhoOpen(false)
        }} />}
      </div>}
    </div>
  )
}
