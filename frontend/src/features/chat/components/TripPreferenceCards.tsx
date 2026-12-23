import { useEffect, useState } from 'react'
import type { SuggestionAnswer, SuggestionCard, NextTripAnswer, NextTripOffer } from '../services/chatApi'

const panel = 'mt-3 space-y-3 rounded-2xl border border-slate-200 bg-slate-50/70 p-3 text-slate-800 shadow-sm sm:p-4'
const primary = 'rounded-lg bg-emerald-800 px-4 py-2 text-sm font-medium text-white disabled:opacity-50'
const secondary = 'rounded-lg border border-slate-200 bg-white px-4 py-2 text-sm font-medium disabled:opacity-50'
function useExpired(expires: string) {
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(expires) - Date.now()))
    return () => clearTimeout(timer)
  }, [expires])
  return expired
}

export function TripPreferenceSuggestionCard({ card, revision, disabled, onAnswer }: {
  card: SuggestionCard; revision?: number; disabled: boolean
  onAnswer: (answer: SuggestionAnswer, revision: number) => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const expired = useExpired(card.expires_at)
  const active = card.status === 'pending' && !expired && (revision === undefined || revision === card.revision)
  const lodgings = card.items.filter(item => item.target_scope === 'lodging')
  function toggle(id: string, lodging: boolean) {
    setSelected(old => old.includes(id) ? old.filter(value => value !== id)
      : [...old.filter(value => !lodging || !lodgings.some(item => item.option_id === value)), id])
  }
  return <section aria-label="Trip preference suggestions" className={panel}>
    <h3 className="font-semibold">Preferences for this trip</h3>
    {card.items.map(item => <label key={item.option_id} className="flex gap-2 rounded-lg border border-slate-200 bg-white p-2 text-sm">
        <input type="checkbox" checked={active ? selected.includes(item.option_id) : item.status === 'accepted'} disabled={disabled || !active} onChange={() => toggle(item.option_id, item.target_scope === 'lodging')} />
        {item.label}
      </label>
    )}
    {active ? <div className="flex flex-wrap gap-2"><button type="button" disabled={disabled} className={secondary} onClick={() => setSelected([...card.items.filter(item => item.target_scope !== 'lodging').map(item => item.option_id), ...(lodgings.length === 1 ? [lodgings[0].option_id] : [])])}>Select all compatible options</button><button type="button" disabled={disabled || !selected.length} className={primary} onClick={() => onAnswer({ offer_id: card.offer_id, decision: 'apply', option_ids: selected }, card.revision)}>Apply</button><button type="button" disabled={disabled} className={secondary} onClick={() => onAnswer({ offer_id: card.offer_id, decision: 'skip', option_ids: [] }, card.revision)}>Skip</button></div>
      : <p role="status" className="text-sm">{{ pending: 'This suggestion is no longer available', applied: 'Preferences applied', partially_applied: 'Selected preferences applied', skipped: 'Skipped', stale: 'This suggestion has changed', expired: 'Expired' }[card.status]}</p>}
  </section>
}

export function NextTripOfferCard({ card, revision, disabled, onAnswer }: {
  card: NextTripOffer; revision?: number; disabled: boolean
  onAnswer: (answer: NextTripAnswer, revision: number) => void
}) {
  const expired = useExpired(card.expires_at)
  const active = card.status === 'pending' && !expired && (revision === undefined || revision === card.revision)
  return <section aria-label="Upcoming trip" className={panel}>
    <h3 className="font-semibold">Upcoming trip</h3>
    <div className="space-y-1 rounded-lg border border-slate-200 bg-white p-3 text-sm">
      {card.destinations.length > 0 && <p>{card.destinations.join(', ')}</p>}
      {card.description && <p>{card.description}</p>}
      {card.start_date && card.end_date && <p>{card.start_date} – {card.end_date}</p>}
      {card.duration_days && <p>{card.duration_days} {card.duration_days === 1 ? 'day' : 'days'}</p>}
      {card.months.length > 0 && <p>{card.months.join(', ')}</p>}
      {card.adults !== null && <p>{card.adults} {card.adults === 1 ? 'adult' : 'adults'}, {card.children ?? 0} {card.children === 1 ? 'child' : 'children'}</p>}
      {Boolean(card.infants || card.pets) && <p>{card.infants ?? 0} {card.infants === 1 ? 'infant' : 'infants'}, {card.pets ?? 0} {card.pets === 1 ? 'pet' : 'pets'} (confirmation needed)</p>}
    </div>
    {active ? <div className="flex flex-wrap gap-2"><button type="button" disabled={disabled} className={primary} onClick={() => onAnswer({ offer_id: card.offer_id, decision: 'continue' }, card.revision)}>Continue with this trip</button><button type="button" disabled={disabled} className={secondary} onClick={() => onAnswer({ offer_id: card.offer_id, decision: 'decline' }, card.revision)}>Suggest another trip</button></div> : <p role="status" className="text-sm">{{ pending: 'This suggestion is no longer available', continued: 'Continuing with this trip', declined: 'Requested another trip', stale: 'Trip plans have changed', expired: 'Expired' }[card.status]}</p>}
  </section>
}
