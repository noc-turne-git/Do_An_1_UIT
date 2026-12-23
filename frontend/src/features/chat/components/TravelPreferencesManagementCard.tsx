import { useEffect, useState } from 'react'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { TravelPreferenceEditor } from '../../preferences/components/TravelPreferenceEditor'
import { preferencePathLabel } from '../../preferences/components/preferenceLabels'
import { preferenceText, type PreferenceCommand, type PreferenceItem, type PreferenceValue } from '../../preferences/travelPreferences'
import type { ManagementAction, ManagementAnswer, ManagementCard } from '../services/chatApi'

function previewValue(value: PreferenceValue) {
  return typeof value === 'object' && 'option' in value ? `Other: ${value.text}` : preferenceText(value)
}

function isEmptyNextTrip(item: PreferenceItem) {
  const { path, value } = item
  if (path !== 'nextTrip' || typeof value !== 'object' || 'option' in value) return false
  return value.hasTrip === false || !(
    value.destination?.trim() || value.destinations?.length || value.description?.trim() ||
    value.startDate || value.endDate || value.flexibleDays || value.flexibleMonths?.length ||
    value.adults || value.children || value.infants || value.pets
  )
}

export function TravelPreferencesManagementCard({ card, revision, disabled, onAction, onAnswer }: {
  card: ManagementCard; revision?: number; disabled: boolean
  onAction: (action: ManagementAction, revision: number) => void
  onAnswer: (answer: ManagementAnswer, revision: number) => void
}) {
  const [expired, setExpired] = useState(false)
  const [edit, setEdit] = useState<PreferenceItem | 'add' | null>(null)
  const [noteDraft, setNoteDraft] = useState<{ group: string; index: number; value: string } | null>(null)
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(card.expires_at) - Date.now()))
    return () => clearTimeout(timer)
  }, [card.expires_at])
  const stale = card.status === 'pending' && (expired || revision !== undefined && revision !== card.revision)
  const pending = card.status === 'pending'
  const nextTripOnly = card.group === 'nextTrip'
  const paths = Object.keys(card.inventory.paths).filter(path =>
    card.inventory.paths[path].multiple || !card.inventory.review_paths.includes(path))
  const savedNotes = Object.entries(card.inventory.legacy_rows ?? {}).filter(([, rows]) => rows.length > 0)
  const emptyNextTrip = card.inventory.items.find(isEmptyNextTrip)
  const groups = new Map<string, { notes: string[]; items: PreferenceItem[] }>(
    savedNotes.map(([group, notes]) => [group, { notes, items: [] }]),
  )
  for (const item of card.inventory.items) {
    if (item === emptyNextTrip) continue
    const group = card.inventory.paths[item.path]?.overlay || 'Next trip'
    const entry = groups.get(group)
    if (entry) entry.items.push(item)
    else groups.set(group, { notes: [], items: [item] })
  }
  const orderedGroups = [...groups].sort(([first], [second]) =>
    Number(second === 'Next trip') - Number(first === 'Next trip'))
  const operation = card.legacy_note
    ? (card.legacy_note.value === null ? 'delete' : 'update')
    : card.command?.action
  const title = pending && operation
    ? { add: 'Add preference', update: 'Edit preference', delete: 'Delete preference' }[operation]
    : nextTripOnly ? 'Next trip' : 'Travel preferences'
  const path = card.command?.path
  const groupLabel = path ? card.inventory.paths[path]?.overlay : card.legacy_note?.group
  const fieldLabel = path ? preferencePathLabel(path) : card.legacy_note && 'Saved note'
  const targetLabel = groupLabel && groupLabel !== fieldLabel ? `${groupLabel} › ${fieldLabel}` : fieldLabel
  function submit(command: PreferenceCommand) {
    if (command.action === 'add' && command.path === 'nextTrip' && emptyNextTrip) {
      // Onboarding can save an explicit absence of plans as the existing trip entry.
      command = { ...command, action: 'update', item_id: emptyNextTrip.id, expected_revision: emptyNextTrip.revision }
    }
    onAction({ card_id: card.card_id, command }, card.revision)
  }
  function submitNote(group: string, index: number, value: string | null) {
    onAction({ card_id: card.card_id, legacy_note: { group, index, value } }, card.revision)
    setNoteDraft(null)
  }
  return <section aria-label={nextTripOnly ? 'Next trip' : 'Travel preferences'} className="mt-3 space-y-3 rounded-2xl border border-slate-200 bg-slate-50/70 p-3 text-slate-800 shadow-sm sm:p-4">
    <h3 className="font-semibold">{title}</h3>
    {pending ? <>
      {targetLabel && <p className="text-sm font-medium text-slate-600">{targetLabel}</p>}
      {card.before !== null && <p className="rounded-lg border border-slate-200 bg-white p-2 text-sm">Current: {previewValue(card.before)}</p>}
      {card.after !== null && <p className="rounded-lg border border-slate-200 bg-white p-2 text-sm">{card.command?.action === 'add' ? '' : 'Proposed change: '}{previewValue(card.after)}</p>}
      {card.legacy_resolution ? <div className="space-y-1 rounded-lg border border-slate-200 bg-white p-2 text-sm">
        <p>Confirm preferences for {card.legacy_resolution.group}. Selected preferences will be kept.</p>
        {Object.entries(card.legacy_resolution.selected).flatMap(([path, values]) => values.map((value, index) => <p key={`${path}-${index}`}>{preferenceText(value)}</p>))}
        {!Object.values(card.legacy_resolution.selected).some(values => values.length) && <p>Remove all previous preferences under review.</p>}
      </div> : card.after === null && <p className="text-sm">Delete the selected preference?</p>}
      {stale ? <p role="status">This confirmation is no longer available. Send your request again in chat.</p> : <div className="flex gap-2"><button type="button" disabled={disabled} className="rounded-lg bg-emerald-800 px-4 py-2 text-white disabled:opacity-50" onClick={() => onAnswer({ proposal_id: card.card_id, decision: 'confirm' }, card.revision)}>Confirm</button><button type="button" disabled={disabled} className="rounded-lg border border-slate-200 bg-white px-4 py-2" onClick={() => onAnswer({ proposal_id: card.card_id, decision: 'cancel' }, card.revision)}>Cancel</button></div>}
    </> : <>
      {card.status !== 'listed' && card.status !== 'pending' && <p role="status" className="text-sm">{{ confirmed: 'Changes saved', cancelled: 'Cancelled', expired: 'Expired', conflict: 'This action is no longer available', unchanged: 'This preference is already saved' }[card.status]}</p>}
      {orderedGroups.map(([group, { notes, items }]) => <section key={group} aria-label={nextTripOnly ? 'Saved plan' : group} className="rounded-lg border border-slate-200 bg-white p-2 text-sm">
        <h4 className="mb-1 text-xs text-slate-500">{nextTripOnly ? 'Saved plan' : group}</h4>
        <div className="divide-y divide-slate-100">
          {notes.map((row, index) => <div key={index} className="py-2 first:pt-0 last:pb-0">
            <div className="flex items-center gap-2">
              <p className="min-w-0 flex-1 whitespace-pre-wrap break-words">{row}</p>
              <button aria-label={`Edit item ${index + 1} in ${group}`} type="button" disabled={disabled || stale}
                onClick={() => {
                  setEdit(null)
                  setNoteDraft({ group, index, value: row })
                }}><Pencil size={16} /></button>
              <button aria-label={`Delete item ${index + 1} in ${group}`} type="button" disabled={disabled || stale}
                onClick={() => submitNote(group, index, null)}><Trash2 size={16} /></button>
            </div>
            {noteDraft?.group === group && noteDraft.index === index && <form className="mt-2 space-y-2" onSubmit={event => {
              event.preventDefault()
              const value = noteDraft.value.trim()
              if (value) submitNote(group, index, value)
            }}>
              <textarea aria-label="Preference note" maxLength={2000} value={noteDraft.value} disabled={disabled || stale}
                onChange={event => setNoteDraft({ ...noteDraft, value: event.target.value })}
                className="w-full rounded-lg border border-slate-200 p-2" />
              <div className="flex gap-2">
                <button type="submit" disabled={disabled || stale || !noteDraft.value.trim()} className="rounded-lg bg-emerald-800 px-3 py-2 text-white disabled:opacity-50">Preview changes</button>
                <button type="button" onClick={() => setNoteDraft(null)} className="rounded-lg border border-slate-200 px-3 py-2">Cancel</button>
              </div>
            </form>}
          </div>)}
          {items.map(item => {
            const label = preferenceText(item.value)
            return <div key={item.id} className="py-2 first:pt-0 last:pb-0">
              <div className="flex items-center gap-2">
                <p className="min-w-0 flex-1 break-words">{label}</p>
                <button aria-label={`Edit ${label}`} type="button" disabled={disabled || stale} onClick={() => setEdit(item)}><Pencil size={16} /></button>
                <button aria-label={`Delete ${label}`} type="button" disabled={disabled || stale}
                  onClick={() => submit({ action: 'delete', path: item.path, item_id: item.id, expected_revision: item.revision })}><Trash2 size={16} /></button>
              </div>
              {typeof edit === 'object' && edit?.id === item.id && <TravelPreferenceEditor inventory={card.inventory} paths={paths} item={edit} disabled={disabled || stale} onSubmit={submit} onCancel={() => setEdit(null)} />}
            </div>
          })}
        </div>
      </section>)}
      {!groups.size && <p className="text-sm">{nextTripOnly ? 'No upcoming trip saved yet.' : 'No preferences in this group yet.'}</p>}
      <div className="flex gap-2"><button type="button" disabled={disabled || stale || !paths.length} className="flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm disabled:opacity-50" onClick={() => { setNoteDraft(null); setEdit('add') }}><Plus size={15} />{nextTripOnly ? 'Add next trip' : 'Add preference'}</button>{card.next_cursor && <button type="button" disabled={disabled || stale} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm" onClick={() => onAction({ card_id: card.card_id, cursor: card.next_cursor! }, card.revision)}>Show more</button>}</div>
      {edit === 'add' && <TravelPreferenceEditor inventory={card.inventory} paths={paths} disabled={disabled || stale} onSubmit={submit} onCancel={() => setEdit(null)} />}
    </>}
  </section>
}
