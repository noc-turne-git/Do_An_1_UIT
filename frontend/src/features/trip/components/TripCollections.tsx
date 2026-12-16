import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Workspace } from '../../itinerary/services/workspaceService'

type Props = {
  tab: 'Ideas' | 'Trip preferences'
  workspace: Workspace
  saving: boolean
  save: (changes: Partial<Pick<Workspace, 'activities' | 'preferences'>>, options?: { onSuccess: () => void }) => void
  duration?: number
}

export function TripCollections({ tab, workspace, saving, save, duration }: Props) {
  const [text, setText] = useState('')
  const [selected, setSelected] = useState('')
  const preferences = workspace.preferences ?? []
  const ideas = workspace.ideas ?? []
  const action = 'rounded-xl bg-slate-900 px-4 py-2 text-sm text-white disabled:opacity-50'
  const field = 'rounded-xl border border-slate-200 px-3 py-2 text-sm'
  return <section className="space-y-4">
    <h2 className="text-2xl font-semibold">{tab}</h2>
    {tab === 'Trip preferences' ? <>
      <form className="flex gap-2" onSubmit={(e) => {
        e.preventDefault()
        if (text.trim()) save({ preferences: [...preferences, { id: crypto.randomUUID(), text: text.trim(), status: 'accepted' }] },
          { onSuccess: () => setText('') })
      }}>
        <input className={field + ' min-w-0 flex-1'} aria-label="Trip preference" maxLength={5000}
          placeholder="Add a preference for this trip" value={text} onChange={(e) => setText(e.target.value)}/>
        <button className={action} disabled={!text.trim() || saving}>Add</button>
      </form>
      {preferences.filter((p) => p.status !== 'dismissed').map((item) => <div key={item.id}
        className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 p-4 text-sm">
        <p className="break-words">{item.text}{item.status === 'suggested' && ' (suggested)'}</p>
        <button disabled={saving} className="text-slate-500 hover:underline" onClick={() => save({
          preferences: preferences.filter((p) => p.id !== item.id),
        })}>Remove</button>
      </div>)}
    </> : <>
      <Link className="inline-block text-sm underline" to="/explore">Explore places to save to this trip</Link>
      {!ideas.length && <p className="text-sm text-slate-500">No ideas saved yet.</p>}
      {ideas.map((idea) => {
        const planned = workspace.activities.find((item) => idea.place_id && item.place_id === idea.place_id)
        return <div key={idea.id} className="rounded-xl border border-slate-200 p-4">
          <div className="flex items-center justify-between gap-3 text-sm">
            <span className="font-medium">{idea.name}</span>
            {planned ? <span>Day {planned.day}</span> : <button className="underline" onClick={() => setSelected(selected === idea.id ? '' : idea.id)}>
              {selected === idea.id ? 'Cancel' : 'Add to itinerary'}
            </button>}
          </div>
          {!planned && selected === idea.id && <form className="mt-4 flex flex-wrap items-end gap-3 text-xs" onSubmit={(event) => {
            event.preventDefault()
            const data = new FormData(event.currentTarget)
            const start = String(data.get('start'))
            const end = String(data.get('end'))
            if (end <= start) {
              const input = event.currentTarget.querySelector<HTMLInputElement>('input[name="end"]')!
              input.setCustomValidity('End time must be later than start time.')
              input.reportValidity()
              input.setCustomValidity('')
              return
            }
            save({ activities: [...workspace.activities, { ...idea, id: crypto.randomUUID(),
              day: Number(data.get('day')), start_time: start, end_time: end }] }, { onSuccess: () => setSelected('') })
          }}>
            <label className="grid gap-1">Day<input className={field} type="number" name="day" min={1} max={duration || 366} required defaultValue={1}/></label>
            <label className="grid gap-1">Start<input className={field} type="time" name="start" required/></label>
            <label className="grid gap-1">End<input className={field} type="time" name="end" required/></label>
            <button className={action} disabled={saving}>Save activity</button>
          </form>}
        </div>
      })}
    </>}
  </section>
}
