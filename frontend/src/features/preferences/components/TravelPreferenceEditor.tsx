import { useState } from 'react'
import type { PreferenceCommand, PreferenceInventory, PreferenceItem, PreferenceValue, NextTripValue } from '../travelPreferences'
import { NextTripStep, type NextTripPreferences } from './NextTripStep'
import { preferencePathLabel } from './preferenceLabels'
import './OnboardingModal.css'

export function TravelPreferenceEditor({ inventory, paths, item, disabled, onSubmit, onCancel, appearance = 'default' }: {
  inventory: PreferenceInventory; paths: string[]; item?: PreferenceItem; disabled: boolean
  onSubmit: (command: PreferenceCommand, revision: string) => void; onCancel: () => void
  appearance?: 'default' | 'personalization'
}) {
  const [path, setPath] = useState(item?.path ?? paths[0] ?? '')
  const [value, setValue] = useState<PreferenceValue>(item?.value ?? '')
  const [revisions] = useState(inventory.path_revisions)
  const spec = inventory.paths[path]
  const profileStyle = appearance === 'personalization'
  const fieldStyle = profileStyle
    ? 'w-full rounded-lg border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 scheme-dark focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-400'
    : 'w-full rounded-lg border border-current/30 bg-transparent p-2'
  const optionStyle = profileStyle ? undefined : 'text-black'
  const trip: NextTripPreferences = { hasTrip: null, description: '', destination: '', startDate: '', endDate: '', adults: 0, children: 0,
    ...(typeof value === 'object' && !('option' in value) ? value : {}) }
  const selected = typeof value === 'object' && 'option' in value ? 'Other' : typeof value === 'string' ? value : ''
  const valid = path === 'nextTrip' ? trip.hasTrip === false || (trip.hasTrip === true && Boolean(trip.destination.trim() || trip.description.trim()))
    : Boolean(selected.trim() && (selected !== 'Other' || (typeof value === 'object' && 'option' in value && value.text.trim())))
  function submit() {
    const next: PreferenceValue = path === 'nextTrip' ? (trip.hasTrip === false ? { hasTrip: false } : trip as NextTripValue)
      : typeof value === 'string' ? value.trim() : 'option' in value ? { ...value, text: value.text.trim() } : value
    onSubmit(item ? { action: 'update', path, item_id: item.id, expected_revision: item.revision, value: next } : { action: 'add', path, value: next }, revisions[path])
  }
  return <form className={profileStyle ? 'space-y-3' : 'mt-3 space-y-3 border-t border-current/20 pt-3'} onSubmit={event => { event.preventDefault(); if (valid && !disabled) submit() }}>
    {profileStyle && item && path !== 'nextTrip' && <p className="text-xs font-medium text-neutral-400">{preferencePathLabel(path)}</p>}
    {!item && <select aria-label="Preference type" className={fieldStyle} value={path} onChange={event => { setPath(event.target.value); setValue('') }}>
      {paths.map(option => <option key={option} value={option} className={optionStyle}>{preferencePathLabel(option)}</option>)}
    </select>}
    {path === 'nextTrip' ? <NextTripStep language="en" compact={!profileStyle} value={trip} onChange={setValue} /> : spec?.choices.length ? <>
      <select aria-label="Preference value" className={fieldStyle} value={selected} onChange={event => setValue(event.target.value === 'Other' ? { option: 'Other', text: '' } : event.target.value)}>
        <option value="" className={optionStyle}>Select an option</option>{spec.choices.map(choice => <option className={optionStyle} key={choice} value={choice}>{choice}</option>)}
      </select>
      {selected === 'Other' && <textarea aria-label="Other preference" maxLength={500} className={fieldStyle} value={typeof value === 'object' && 'option' in value ? value.text : ''} onChange={event => setValue({ option: 'Other', text: event.target.value })} />}
    </> : <textarea aria-label="Preference value" maxLength={spec?.text_limit ?? 2000} className={fieldStyle} value={typeof value === 'string' ? value : ''} onChange={event => setValue(event.target.value)} />}
    {profileStyle
      ? <div className="flex flex-wrap justify-end gap-2">
        <button type="button" onClick={onCancel} className="rounded-lg px-3.5 py-2 text-xs font-medium text-neutral-300 hover:bg-white/10">Cancel</button>
        <button type="submit" disabled={disabled || !valid} className="rounded-lg bg-neutral-100 px-3.5 py-2 text-xs font-semibold text-neutral-900 hover:bg-white disabled:opacity-50">Save</button>
      </div>
      : path === 'nextTrip'
        ? <div className="flex flex-wrap justify-end gap-2">
          <button type="button" onClick={onCancel} className="rounded-lg px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100">Cancel</button>
          <button type="submit" disabled={disabled || !valid} className="rounded-lg bg-emerald-800 px-3.5 py-2 text-sm font-semibold text-white hover:bg-emerald-900 disabled:bg-slate-200 disabled:text-slate-500">Save</button>
        </div>
        : <div className="flex flex-wrap gap-2"><button type="submit" disabled={disabled || !valid} className="rounded-full border border-current px-4 py-2 disabled:opacity-50">Save</button><button type="button" onClick={onCancel} className="rounded-full px-4 py-2">Cancel</button></div>}
  </form>
}
