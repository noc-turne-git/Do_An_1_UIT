import { useState } from 'react'
import { Download, MapPin, MoreHorizontal, Plus, Share2, Users } from 'lucide-react'
import type { Trip } from '../types'
import { Button } from '../../../components/Button'
import { SavedIdeasBoard } from '../../idea/components/SavedIdeasBoard'
import { CalendarBoard, ItineraryBoard, LocalItineraryBoard, PreferencesBoard } from '../../itinerary'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { TripMap } from '../../map'
import { SavedCalendar, SavedMap, SavedPreferences } from './SavedTripTabs'

type Tab = 'Ideas' | 'Itinerary' | 'Trip preferences' | 'Calendar' | 'Map'
const tabs: Tab[] = ['Itinerary', 'Ideas', 'Trip preferences', 'Calendar', 'Map']

export function TripWorkspace({ trip, savedTrip }: {
  trip: Trip
  savedTrip?: { itinerary: SavedItinerary | null; conversationId?: string | null; onPlanWithIdea?: (prompt: string) => void }
}) {
  const [tab, setTab] = useState<Tab>('Itinerary')
  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const [notes, setNotes] = useState<string[]>([])
  const [shareStatus, setShareStatus] = useState('')
  const saved = savedTrip?.itinerary
  const travelerCount = savedTrip ? saved?.details?.travelers : trip.travelers.length
  const summary = [trip.when || trip.duration, travelerCount != null ? `${travelerCount} travelers` : '', trip.budget].filter(Boolean).join(' · ')

  const share = async () => {
    try {
      await navigator.clipboard.writeText(new URL(`/trips/${trip.id}`, window.location.origin).href)
      setShareStatus('Trip link copied.')
    } catch {
      setShareStatus('Could not copy trip link.')
    }
  }

  const exportItinerary = () => {
    if (!saved) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(saved, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `trip-${trip.id}.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-white lg:rounded-l-[24px] lg:border-l lg:border-slate-200/80 lg:shadow-[-12px_0_35px_-20px_rgba(15,23,42,0.25)]">
      <header className="flex min-h-16 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-3 sm:px-8">
        <div className="flex items-center gap-3 text-slate-400">
          {!savedTrip && <div className="flex -space-x-2" aria-label={`${trip.travelers.length} trip members`}>
            {trip.travelers.slice(0, 3).map((traveler, index) => (
              <span key={`${traveler}-${index}`} className={`grid h-7 w-7 place-items-center rounded-full border-2 border-white text-[9px] font-bold ${['bg-amber-100 text-amber-800', 'bg-emerald-100 text-emerald-800', 'bg-indigo-100 text-indigo-800'][index % 3]}`}>{traveler.slice(0, 2)}</span>
            ))}
          </div>}
          {travelerCount != null && <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-500"><Users className="h-4 w-4" /> {travelerCount}</span>}
          {savedTrip && <span className="rounded-full bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">Saved trip</span>}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {shareStatus && <span role="status" className="text-xs text-slate-500">{shareStatus}</span>}
          {savedTrip ? <>
            <Button onClick={() => void share()} className="!h-8 !rounded-full !px-3.5 !text-xs"><Share2 size={14} /> Share</Button>
            <Button onClick={exportItinerary} disabled={!saved} className="!h-8 !rounded-full !px-3.5 !text-xs"><Download size={14} /> Export</Button>
          </> : <>
            <Button className="!h-8 !rounded-full !px-3.5 !text-xs"><Plus size={14} /> Invite</Button>
            <Button onClick={() => void share()} className="!h-8 !rounded-full !px-3.5 !text-xs"><Share2 size={14} /> Share / Export</Button>
            <Button onClick={() => setNoteOpen(!noteOpen)} className="!h-8 !rounded-full !px-3.5 !text-xs"><Plus size={14} /> Add note</Button>
            <Button aria-label="More trip actions" className="!h-8 !w-8 !rounded-full !p-0"><MoreHorizontal size={16} /></Button>
          </>}
        </div>
      </header>
      <nav className="flex shrink-0 gap-6 overflow-x-auto border-b border-slate-200/80 bg-white px-5 sm:gap-8 sm:px-8" aria-label="Trip workspace tabs">
        {tabs.map((item) => <button key={item} role="tab" aria-selected={tab === item} onClick={() => setTab(item)}
          className={`shrink-0 border-b-2 py-3.5 text-sm tracking-wide transition-colors ${tab === item ? 'border-slate-900 font-semibold text-slate-900' : 'border-transparent font-medium text-slate-500 hover:text-slate-900'}`}>{item}</button>)}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-6 sm:px-8">
        <div className="mb-6 flex items-center gap-4 rounded-2xl border border-neutral-200 p-4">
          {trip.cover ? <img src={trip.cover} alt="" className="h-16 w-16 shrink-0 rounded-xl object-cover" />
            : <div className="grid h-16 w-16 shrink-0 place-items-center rounded-xl bg-emerald-50 text-emerald-700"><MapPin size={27} /></div>}
          <div className="min-w-0">
            <p className="text-lg font-semibold text-neutral-900">{trip.name}</p>
            {trip.destination !== trip.name && <p className="mt-1 text-sm text-neutral-500">{trip.destination}</p>}
            <p className="mt-1 text-xs text-neutral-500">{summary}</p>
          </div>
        </div>
        {noteOpen && <form onSubmit={(event) => {
          event.preventDefault()
          if (note.trim()) setNotes((items) => [...items, note.trim()])
          setNote('')
          setNoteOpen(false)
        }} className="mb-4 flex gap-2">
          <input autoFocus value={note} onChange={(event) => setNote(event.target.value)} placeholder="Add a trip note" className="min-w-0 flex-1 rounded-xl border border-slate-200 p-3 text-sm" />
          <Button variant="primary" type="submit">Save note</Button>
        </form>}
        {notes.map((item, index) => <p key={index} className="mb-3 rounded-xl border border-amber-100 bg-amber-50 p-3 text-sm text-slate-700">{item}</p>)}
        {tab === 'Ideas' ? <SavedIdeasBoard conversationId={savedTrip?.conversationId ?? undefined} onPlanWithIdea={savedTrip?.onPlanWithIdea} />
          : savedTrip ? (saved ? <>
            {tab === 'Itinerary' && <ItineraryBoard {...saved} />}
            {tab === 'Trip preferences' && <SavedPreferences {...saved} />}
            {tab === 'Calendar' && <SavedCalendar {...saved} />}
            {tab === 'Map' && <SavedMap {...saved} />}
          </> : <p className="text-sm text-neutral-500">No saved itinerary yet.</p>)
            : <>
              {tab === 'Itinerary' && <LocalItineraryBoard duration={trip.duration} showSampleData={trip.id === 'dalat'} />}
              {tab === 'Trip preferences' && <PreferencesBoard />}
              {tab === 'Calendar' && <CalendarBoard when={trip.when} showSampleData={trip.id === 'dalat'} />}
              {tab === 'Map' && <TripMap destination={trip.destination} />}
            </>}
      </div>
    </section>
  )
}
