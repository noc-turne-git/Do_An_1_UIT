import { IdeaBoard } from '../../idea'
import { TripSchedule } from '../../itinerary/components/TripSchedule'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { tripService } from '../services/tripService'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { loadWorkspace, workspaceRequest, type Workspace, type WorkspaceChanges } from '../../itinerary/services/workspaceService'
import { TripActions, type TripAction } from './TripActions'
import { TripNoteComposer } from './TripNoteComposer'
import { lazy, Suspense, useState } from 'react'
import { ChevronDown, Download, MapPin, MoreHorizontal, Plus, Share2, Users } from 'lucide-react'
import type { Trip } from '../types'
import { Button } from '../../../components/Button'
import { SavedIdeasBoard } from '../../idea/components/SavedIdeasBoard'
import { CalendarBoard, ItineraryBoard, LocalItineraryBoard, PreferencesBoard } from '../../itinerary'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { PlaceDetailsMap as TripMap } from '../../place/components/PlaceDetailsMap'
import { SavedCalendar, SavedMap, SavedPreferences } from './SavedTripTabs'

const SavedRoadMap = lazy(() => import('./TripMapPanel').then((module) => ({ default: module.SavedItineraryMap })))

type Tab = 'Ideas' | 'Itinerary' | 'Trip preferences' | 'Calendar' | 'Map'
const tabs: Tab[] = ['Itinerary', 'Ideas', 'Trip preferences', 'Calendar', 'Map']

type ItineraryWorkspace = {
  itinerary: SavedItinerary | null
  conversationId?: string | null
  onPlanWithIdea?: (prompt: string) => void
}

export function TripWorkspace({ trip, savedTrip, draftTrip }: {
  trip: Trip
  savedTrip?: ItineraryWorkspace
  draftTrip?: ItineraryWorkspace
}) {
  const [tab, setTab] = useState<Tab>('Itinerary')
  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const [notes, setNotes] = useState<string[]>([])
  const [shareStatus, setShareStatus] = useState('')
  const workspace = savedTrip ?? draftTrip
  const itinerary = workspace?.itinerary
  const routeMethod = itinerary?.itinerary.routing_estimate?.provenance?.method
  const travelerCount = workspace ? itinerary?.details?.travelers : trip.travelers.length
  const summary = [trip.when || trip.duration, travelerCount != null ? `${travelerCount} travelers` : '', trip.budget].filter(Boolean).join(' · ')

  const share = async () => {
    try {
      const url = await tripService.viewLink(trip.id)
      await navigator.clipboard.writeText(url)
      setShareStatus('View-only link copied. It expires in 7 days.')
    } catch {
      setShareStatus('Could not copy trip link.')
    }
  }

  const exportItinerary = () => {
    if (!savedTrip?.itinerary) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(savedTrip.itinerary, null, 2)], { type: 'application/json' }))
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
          {!workspace && <div className="flex -space-x-2" aria-label={`${trip.travelers.length} trip members`}>
            {trip.travelers.slice(0, 3).map((traveler, index) => (
              <span key={`${traveler}-${index}`} className={`grid h-7 w-7 place-items-center rounded-full border-2 border-white text-[9px] font-bold ${['bg-amber-100 text-amber-800', 'bg-emerald-100 text-emerald-800', 'bg-indigo-100 text-indigo-800'][index % 3]}`}>{traveler.slice(0, 2)}</span>
            ))}
          </div>}
          {travelerCount != null && <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-500"><Users className="h-4 w-4" /> {travelerCount}</span>}
          {savedTrip && <span className="rounded-full bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">Saved trip</span>}
          {draftTrip && <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">Unsaved itinerary</span>}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {shareStatus && <span role="status" className="text-xs text-slate-500">{shareStatus}</span>}
          {savedTrip ? <>
            <Link to={`/trips/${trip.id}?workspace=edit&tab=${encodeURIComponent(tab)}`} className="text-xs font-medium text-slate-600 underline">Edit workspace</Link>
            <Button onClick={() => void share()} className="!h-8 !rounded-full !px-3.5 !text-xs"><Share2 size={14} /> Share</Button>
            <Button onClick={exportItinerary} disabled={!itinerary} className="!h-8 !rounded-full !px-3.5 !text-xs"><Download size={14} /> Export</Button>
          </> : !draftTrip && <>
            <Button className="!h-8 !rounded-full !px-3.5 !text-xs"><Plus size={14} /> Invite</Button>
            <Button onClick={() => void share()} className="!h-8 !rounded-full !px-3.5 !text-xs"><Share2 size={14} /> Share / Export</Button>
            <Button onClick={() => setNoteOpen(!noteOpen)} className="!h-8 !rounded-full !px-3.5 !text-xs"><Plus size={14} /> Add note</Button>
            <Button aria-label="More trip actions" className="!h-8 !w-8 !rounded-full !p-0"><MoreHorizontal size={16} /></Button>
          </>}
        </div>
      </header>
      <nav role="tablist" className="flex shrink-0 gap-6 overflow-x-auto border-b border-slate-200/80 bg-white px-5 sm:gap-8 sm:px-8" aria-label="Trip workspace tabs">
        {tabs.map((item) => <button key={item} role="tab" aria-selected={tab === item} onClick={() => setTab(item)}
          className={`shrink-0 border-b-2 py-3.5 text-sm tracking-wide transition-colors ${tab === item ? 'border-slate-900 font-semibold text-slate-900' : 'border-transparent font-medium text-slate-500 hover:text-slate-900'}`}>{item}</button>)}
      </nav>
      <div className={`min-h-0 flex-1 overflow-y-auto ${tab === 'Map' ? 'flex flex-col p-3 sm:p-4' : 'px-5 py-6 sm:px-8'}`}>
        {tab !== 'Map' && <div className="mb-6 flex shrink-0 items-center gap-4 rounded-2xl border border-neutral-200 p-4">
          {trip.cover ? <img src={trip.cover} alt="" className="h-16 w-16 shrink-0 rounded-xl object-cover" />
            : <div className="grid h-16 w-16 shrink-0 place-items-center rounded-xl bg-emerald-50 text-emerald-700"><MapPin size={27} /></div>}
          <div className="min-w-0">
            <p className="text-lg font-semibold text-neutral-900">{trip.name}</p>
            {trip.destination !== trip.name && <p className="mt-1 text-sm text-neutral-500">{trip.destination}</p>}
            <p className="mt-1 text-xs text-neutral-500">{summary}</p>
          </div>
        </div>}
        {noteOpen && <form onSubmit={(event) => {
          event.preventDefault()
          if (note.trim()) setNotes((items) => [...items, note.trim()])
          setNote('')
          setNoteOpen(false)
        }} className="mb-4 flex shrink-0 gap-2">
          <input autoFocus value={note} onChange={(event) => setNote(event.target.value)} placeholder="Add a trip note" className="min-w-0 flex-1 rounded-xl border border-slate-200 p-3 text-sm" />
          <Button variant="primary" type="submit">Save note</Button>
        </form>}
        {notes.map((item, index) => <p key={index} className="mb-3 shrink-0 rounded-xl border border-amber-100 bg-amber-50 p-3 text-sm text-slate-700">{item}</p>)}
        {tab === 'Ideas' ? <SavedIdeasBoard key={trip.id} destination={trip.destination} conversationId={workspace?.conversationId ?? undefined} onPlanWithIdea={workspace?.onPlanWithIdea} />
          : workspace ? (itinerary ? <>
            {tab === 'Itinerary' && <ItineraryBoard {...itinerary} />}
            {tab === 'Trip preferences' && <SavedPreferences {...itinerary} />}
            {tab === 'Calendar' && <SavedCalendar {...itinerary} />}
            {tab === 'Map' && (routeMethod === 'OSRM' || routeMethod === 'HAVERSINE'
              ? <Suspense fallback={<p role="status">Đang tải bản đồ…</p>}><SavedRoadMap {...itinerary} destination={trip.destination} /></Suspense>
              : <SavedMap {...itinerary} />)}
          </> : <p className="text-sm text-neutral-500">No saved itinerary yet.</p>)
            : <>
              {tab === 'Itinerary' && <LocalItineraryBoard duration={trip.duration} showSampleData={trip.id === 'dalat'} />}
              {tab === 'Trip preferences' && <p className="text-sm text-neutral-500">No trip preferences yet.</p>}
              {tab === 'Calendar' && <CalendarBoard when={trip.when} editable={false} />}
              {tab === 'Map' && <TripMap destination={trip.destination} />}
            </>}
      </div>
    </section>
  )
}

const SavedTripMap = lazy(() => import('./TripMapPanel').then((module) => ({ default: module.SavedTripMap })))

type Props = { trip: Trip; generated?: SavedItinerary | null; duration?: number; canManage?: boolean }

export function EditableTripWorkspace({ trip, generated, duration, canManage = true }: Props) {
  const tripId = trip.id
  const userId = useAuthStore((state) => state.user?.id)
  const [action, setAction] = useState<TripAction | null>(null)
  const [params, setParams] = useSearchParams()
  const tab = tabs.find((name) => name === params.get('tab')) ?? 'Itinerary'
  const client = useQueryClient()
  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const key = ['trip-workspace', tripId, userId]
  const { data: workspace } = useQuery({
    queryKey: key, queryFn: ({ signal }) => loadWorkspace(tripId, signal),
    enabled: !!userId, refetchOnMount: false, retry: false,
  })
  const update = useMutation({
    mutationFn: (changes: WorkspaceChanges) =>
      workspaceRequest<Workspace>(`/trips/${tripId}/workspace`, {
        method: 'PATCH', body: JSON.stringify({ expected_revision: workspace!.revision, ...changes }),
      }),
    onSuccess: (result, changes) => {
      client.setQueryData(key, result)
      void client.invalidateQueries({ queryKey: ['trip-map', tripId] })
      if (changes.notes) { setNote(''); setNoteOpen(false) }
    },
    onError: () => { void client.invalidateQueries({ queryKey: key }) },
  })
  if (!workspace || !userId) return null
  return <section className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-white lg:rounded-l-[24px] lg:border-l lg:border-slate-200/80 lg:shadow-[-12px_0_35px_-20px_rgba(15,23,42,0.25)]">
    <header className="flex min-h-16 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-3 sm:px-8">
      <div className="flex items-center gap-3 text-slate-400"><span className="hidden h-7 w-7 items-center justify-center rounded-full border border-slate-200 sm:flex"><ChevronDown className="h-4 w-4 -rotate-90" /></span><div className="flex -space-x-2" aria-label={`${trip.travelers.length} trip members`}>{trip.travelers.slice(0, 3).map((traveler, index) => <span key={`${traveler}-${index}`} className={`grid h-7 w-7 place-items-center rounded-full border-2 border-white text-[9px] font-bold ${['bg-amber-100 text-amber-800', 'bg-emerald-100 text-emerald-800', 'bg-indigo-100 text-indigo-800'][index % 3]}`}>{traveler.slice(0, 2)}</span>)}</div><span className="hidden items-center gap-1 text-xs font-medium text-slate-500 sm:inline-flex"><Users className="h-3.5 w-3.5" /> {trip.travelers.length}</span></div>
      <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
        {generated && <Link to={`/trips/${tripId}`} className="text-xs font-medium text-slate-600 underline">View saved itinerary</Link>}
        {canManage && <Button onClick={() => setAction('invite')} className="!h-8 !rounded-full !border-slate-200 !px-3.5 !text-xs"><Plus className="mr-1 h-3.5 w-3.5"/>Invite</Button>}
        {canManage && <Button onClick={() => setAction('share')} className="!h-8 !rounded-full !border-slate-200 !px-3.5 !text-xs"><Share2 className="mr-1 h-3.5 w-3.5"/>Share</Button>}
        <TripNoteComposer open={noteOpen} note={note} saving={update.isPending}
          error={update.isError && !!update.variables?.notes} onToggle={() => setNoteOpen((open) => !open)}
          onClose={() => setNoteOpen(false)} onChange={setNote}
          onSave={() => update.mutate({ notes: [...(workspace.notes ?? []), { id: crypto.randomUUID(), text: note.trim() }] })}/>
        {canManage && <Button onClick={() => setAction('more')} aria-label="More trip actions" className="!h-8 !w-8 !rounded-full !border-slate-200 !p-0"><MoreHorizontal className="h-4 w-4"/></Button>}
      </div>
    </header>
    <nav role="tablist" className="flex shrink-0 gap-6 overflow-x-auto border-b border-slate-200/80 bg-white px-5 sm:gap-8 sm:px-8" aria-label="Trip workspace tabs">{tabs.map((item) => <button key={item} role="tab" aria-selected={tab === item} onClick={() => {
        const next = new URLSearchParams(params)
        next.set('tab', item)
        setParams(next)
      }} className={`shrink-0 border-b-2 py-3.5 text-xs tracking-wide transition-colors ${tab === item ? 'border-slate-900 font-semibold text-slate-900' : 'border-transparent font-medium text-slate-500 hover:text-slate-900'}`}>{item}</button>)}</nav>
    <div className="min-h-0 flex-1 overflow-y-auto px-5 py-6 sm:px-8">
      {action && <TripActions action={action} tripId={tripId} tripName={trip.name} userId={userId} onClose={() => setAction(null)}/>}
      {update.isError && (!noteOpen || !update.variables?.notes) && <p role="alert" className="mb-3 text-sm text-red-700">Changes could not be saved. Check the latest trip and try again.</p>}
      {workspace.notes?.map((item) => <p className="mb-3 whitespace-pre-wrap break-words rounded-xl border border-amber-100 bg-amber-50 p-3 text-sm text-slate-700" key={item.id}>{item.text}</p>)}
      {(tab === 'Itinerary' || tab === 'Calendar') && <TripSchedule key={trip.id} tripId={trip.id} title={trip.name} destination={trip.destination} when={trip.when} tab={tab} initialWorkspace={workspace} generated={generated}/>}
      {tab === 'Ideas' && <IdeaBoard workspace={workspace} duration={duration} saving={update.isPending} save={update.mutate}/>}
      {tab === 'Trip preferences' && <PreferencesBoard items={workspace.preferences ?? []} saving={update.isPending} save={update.mutate}/>}
      {tab === 'Map' && <Suspense fallback={<p role="status">Đang tải bản đồ…</p>}><SavedTripMap destination={trip.destination} workspace={workspace} userId={userId} saved={generated}/></Suspense>}
    </div>
  </section>
}
