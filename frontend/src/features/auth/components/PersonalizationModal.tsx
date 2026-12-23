import { useAuthStore } from '../store/useAuthStore'
import { useEffect, useRef, useState } from 'react'
import { BedDouble, MapPin, Pencil, Plus, Sparkles, Trash2, UsersRound, Utensils, Wallet, X } from 'lucide-react'
import { TravelPreferenceEditor } from '../../preferences/components/TravelPreferenceEditor'
import { preferenceText, type PreferenceCommand, type PreferenceItem, type PreferenceValue } from '../../preferences/travelPreferences'

type Profile = Record<string, unknown>
const preferenceGroups = [
  { title: 'Travel party', Icon: UsersRound },
  { title: 'Accommodation', Icon: BedDouble },
  { title: 'Budget', Icon: Wallet },
  { title: 'Food', Icon: Utensils },
  { title: 'Interests', Icon: Sparkles },
  { title: 'Next trip', Icon: MapPin },
]
const rowAction = 'grid size-8 shrink-0 place-items-center rounded-lg text-neutral-400 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-not-allowed disabled:opacity-40'

function readProfile(): Record<string, unknown> {
  const { user, preferences } = useAuthStore.getState()
  return { ...preferences, firstName: user?.firstName ?? '', lastName: user?.lastName ?? '' }
}
function text(value: unknown) { return typeof value === 'string' ? value.trim() : '' }
function object(value: unknown): Profile { return value && typeof value === 'object' && !Array.isArray(value) ? value as Profile : {} }
function list(value: unknown) { return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [] }

export function PersonalizationModal({ onClose }: { onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const [profile, setProfile] = useState(readProfile)
  const [notice, setNotice] = useState('')
  const [saving, setSaving] = useState(false)
  const inventory = useAuthStore(state => state.travelPreferences)
  const [editing, setEditing] = useState<{ group: string; item?: PreferenceItem } | null>(null)
  const [reviewEditor, setReviewEditor] = useState<string | null>(null)
  const [reviewSelection, setReviewSelection] = useState<Record<string, PreferenceValue[]>>({})
  const memory = !Object.hasOwn(profile, 'longTermMemory') || profile.longTermMemory === true
  const personality = ['neutral', 'casual', 'professional'].includes(text(profile.personality)) ? text(profile.personality) : 'neutral'

  useEffect(() => {
    const refresh = () => { void useAuthStore.getState().refreshProfile().then(() => setProfile(readProfile())) }
    refresh()
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [])

  useEffect(() => {
    const dialog = dialogRef.current
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    dialog?.showModal()
    return () => { dialog?.close(); document.body.style.overflow = previousOverflow }
  }, [])

  useEffect(() => {
    if (notice !== 'Personalization updated successfully.') return
    const timer = window.setTimeout(() => setNotice(''), 4000)
    return () => window.clearTimeout(timer)
  }, [notice])

  async function save(changes: Profile) {
    if (saving) return false
    setNotice('')
    setSaving(true)
    try {
      await useAuthStore.getState().savePreferences(changes)
      setProfile(readProfile())
      setNotice('Personalization updated successfully.')
      return true
    } catch { setNotice('Your settings could not be saved. Please try again.'); return false }
    finally { setSaving(false) }
  }

  async function submit(command: PreferenceCommand, revision: string) {
    if (saving) return
    setSaving(true)
    try {
      await useAuthStore.getState().editTravelPreference(command, revision)
      setProfile(readProfile()); setEditing(null); setNotice('Personalization updated successfully.')
    } catch { setNotice('Your settings could not be saved. Refresh your profile and try again.') }
    finally { setSaving(false) }
  }

  async function resolve(group: string) {
    if (!inventory || saving) return
    setSaving(true)
    try {
      await useAuthStore.getState().resolvePreferenceOverlay(group, Object.fromEntries(Object.entries(reviewSelection).filter(([path]) => (inventory.paths[path]?.overlay || 'Next trip') === group)), inventory.revision)
      setProfile(readProfile()); setReviewSelection({}); setReviewEditor(null); setEditing(null); setNotice('Personalization updated successfully.')
    } catch { setNotice('Your settings could not be saved. Refresh your profile and try again.') }
    finally { setSaving(false) }
  }

  return <dialog ref={dialogRef} aria-labelledby="personalization-title" onCancel={onClose} className="fixed inset-0 m-auto max-h-[calc(100dvh-24px)] w-[calc(100vw-24px)] max-w-[590px] overflow-y-auto rounded-[22px] border border-[#282828] bg-[#111] p-6 text-neutral-200 shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm sm:p-8">
    <button type="button" aria-label="Close personalization" onClick={onClose} className="absolute right-4 top-4 grid h-8 w-8 cursor-pointer place-items-center rounded-full hover:bg-white/10 focus-visible:outline-2 focus-visible:outline-white"><X size={20} /></button>
    <h1 id="personalization-title" className="mb-7 text-base font-semibold">Personalization</h1>
    {notice && <div role={notice === 'Personalization updated successfully.' ? 'status' : 'alert'} className={`sticky top-0 z-10 mb-4 flex items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm shadow-lg ${notice === 'Personalization updated successfully.' ? 'border-emerald-200 bg-emerald-50 text-emerald-900' : 'border-red-200 bg-red-50 text-red-900'}`}>
      {notice}
      <button type="button" aria-label="Dismiss notification" onClick={() => setNotice('')} className="cursor-pointer rounded px-2 py-1 hover:bg-black/5">×</button>
    </div>}
    <section className="border-b border-neutral-800 py-6"><label htmlFor="communication-style" className="text-sm font-semibold">Communication style</label><p className="mb-3 mt-1 text-xs text-neutral-400">Choose how you would like Travelio to communicate with you</p><select disabled={saving} id="communication-style" value={personality} onChange={(event) => save({ personality: event.target.value })} className="h-9 w-52 max-w-full rounded-full border border-neutral-700 bg-[#111] px-3 text-xs outline-none focus:border-white cursor-pointer"><option value="neutral">Neutral</option><option value="casual">Casual</option><option value="professional">Professional</option></select></section>
    <section className="pt-6"><div className="flex items-start justify-between gap-5"><div><h2 id="memory-label" className="text-sm font-semibold">Long-term memory</h2><p id="memory-description" className="mt-1 max-w-[390px] text-xs leading-relaxed text-neutral-400">Allow Travelio to manage your saved places and travel preferences in chat and suggest them for a trip.</p></div><button type="button" disabled={saving} role="switch" aria-checked={memory} aria-labelledby="memory-label" aria-describedby="memory-description" onClick={() => save({ longTermMemory: !memory })} className={`mt-1 flex h-5 w-10 shrink-0 cursor-pointer items-center rounded-full p-0.5 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-white ${memory ? 'justify-end bg-white' : 'justify-start bg-neutral-600'}`}><span className="h-4 w-4 rounded-full bg-[#111]" /></button></div>
      <div className="mt-6 space-y-5">{preferenceGroups.map(({ title, Icon }) => {
        const paths = Object.keys(inventory?.paths ?? {}).filter(path => (inventory?.paths[path].overlay || 'Next trip') === title)
        const entries = inventory?.items.filter(item => paths.includes(item.path)) ?? []
        const legacy = object(profile.personalizationMemories)[title]
        const reviewPaths = paths.filter(path => inventory?.review_paths.includes(path))
        const needsReview = reviewPaths.length > 0
        return <section key={title}>
          <div className="mb-2 flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold"><Icon size={15} aria-hidden="true" className="text-neutral-400" />{title}</h3>
            <button type="button" disabled={!inventory || needsReview || saving} aria-label={`Add ${title.toLowerCase()} memory`} onClick={() => setEditing({ group: title })} className="flex h-8 cursor-pointer items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-neutral-400 hover:bg-white/10 hover:text-white disabled:cursor-not-allowed disabled:opacity-40"><Plus size={14} />Add</button>
          </div>
          {needsReview && <div className="space-y-2 rounded-xl border border-neutral-700 p-3 text-xs">
            <p>Review your previous memories. Confirm the typed preferences you want to keep. Unselected values will be removed from this group.</p>
            {list(legacy).map((row, index) => <p key={index}>{row}</p>)}
            {reviewPaths.flatMap(path => (inventory?.legacy_values[path] ?? []).map((value, index) => <label key={`${path}-${index}`} className="flex items-center gap-2"><input type="checkbox" checked={reviewSelection[path]?.includes(value) ?? false} onChange={event => setReviewSelection(old => ({ ...old, [path]: event.target.checked ? [...(old[path] ?? []), value] : (old[path] ?? []).filter(item => item !== value) }))} />{preferenceText(value)}</label>))}
            {inventory && <><button type="button" disabled={saving} className="rounded-full border px-3 py-1" onClick={() => setReviewEditor(title)}>Add a typed preference</button>
              {reviewEditor === title && <TravelPreferenceEditor appearance="personalization" inventory={inventory} paths={reviewPaths} disabled={saving} onCancel={() => setReviewEditor(null)} onSubmit={command => {
                if (command.action !== 'add') return
                setReviewSelection(old => ({ ...old, [command.path]: inventory.paths[command.path].multiple ? [...(old[command.path] ?? []).filter(value => JSON.stringify(value) !== JSON.stringify(command.value)), command.value] : [command.value] }))
                setReviewEditor(null)
              }} />}
              {reviewPaths.flatMap(path => (reviewSelection[path] ?? []).filter(value => !(inventory.legacy_values[path] ?? []).includes(value)).map((value, index) => <label key={`${path}-added-${index}`} className="flex items-center gap-2"><input type="checkbox" checked onChange={() => setReviewSelection(old => ({ ...old, [path]: old[path].filter(row => row !== value) }))} />{preferenceText(value)}</label>))}</>}
            <button disabled={saving || !inventory} type="button" className="rounded-full border px-3 py-1" onClick={() => resolve(title)}>Confirm selected preferences</button>
          </div>}
          {inventory && entries.length > 0 ? <div className="space-y-2">{entries.map(item => {
            const label = preferenceText(item.value)
            const editedItem = editing?.group === title && editing.item?.id === item.id ? editing.item : null
            const locked = saving || reviewPaths.includes(item.path)
            return <div key={item.id} className={`rounded-xl border bg-neutral-900 px-3 text-sm ${editedItem ? 'border-neutral-600 py-3' : 'border-neutral-800 py-1.5'}`}>
              {editedItem
                ? <TravelPreferenceEditor appearance="personalization" inventory={inventory} paths={paths} item={editedItem} disabled={locked} onSubmit={submit} onCancel={() => setEditing(null)} />
                : <div className="flex items-center gap-2">
                  <p className="min-w-0 flex-1 break-words">{label}</p>
                  <button type="button" disabled={locked} aria-label={`Edit memory: ${label}`} onClick={() => setEditing({ group: title, item })} className={`${rowAction} hover:bg-white/10 hover:text-white`}><Pencil size={15} /></button>
                  <button type="button" disabled={locked} aria-label={`Delete memory: ${label}`} onClick={() => submit({ action: 'delete', path: item.path, item_id: item.id, expected_revision: item.revision }, inventory.revision)} className={`${rowAction} hover:bg-red-500/10 hover:text-red-300`}><Trash2 size={15} /></button>
                </div>}
            </div>
          })}</div> : !needsReview && <p className="text-xs text-neutral-500">{inventory ? 'No preferences saved yet.' : 'Preferences are unavailable.'}</p>}
          {editing?.group === title && !editing.item && inventory && <div className="mt-2 rounded-xl border border-neutral-600 bg-neutral-900 p-3"><TravelPreferenceEditor key={title} appearance="personalization" inventory={inventory} paths={paths} disabled={saving} onSubmit={submit} onCancel={() => setEditing(null)} /></div>}
        </section>
      })}</div>
    </section>
  </dialog>
}
