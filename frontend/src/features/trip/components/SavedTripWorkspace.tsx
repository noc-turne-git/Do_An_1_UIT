import { lazy, Suspense, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { ArrowLeft, CalendarDays, MapPin, Plus, Users, Wallet } from 'lucide-react'
import { TripSchedule } from '../../itinerary/components/TripSchedule'
import type { SavedTrip } from '../../itinerary/services/itineraryService'
import { workspaceRequest, type Workspace } from '../../itinerary/services/workspaceService'
import { useTripResize } from '../hooks/useTripResize'
import { TripConversations } from './TripConversations'
import { TripCollections } from './TripCollections'

const SavedTripMap = lazy(() => import('./TripMapPanel').then((m) => ({ default: m.SavedTripMap })))
const tabs = ['Itinerary', 'Ideas', 'Trip preferences', 'Calendar', 'Map'] as const

type Props = { trip: SavedTrip; workspace: Workspace; tripId: string; userId: string }

export function SavedTripWorkspace({ trip, tripId, userId, workspace }: Props) {
  const [params, setParams] = useSearchParams()
  const tab = tabs.find((name) => name === params.get('tab')) ?? 'Itinerary'
  const { sidebar, separator, resizing } = useTripResize()
  const client = useQueryClient()
  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const when = [trip.start_date, trip.end_date].filter(Boolean).join(' – ')
  const duration = trip.start_date && trip.end_date ? 1 + (Date.parse(trip.end_date) - Date.parse(trip.start_date)) / 86400000 : undefined
  const key = ['trip-workspace', tripId, userId]
  const update = useMutation({
    mutationFn: (changes: Partial<Pick<Workspace, 'ideas' | 'preferences' | 'activities' | 'notes'>>) =>
      workspaceRequest<Workspace>(`/trips/${tripId}/workspace`, {
        method: 'PATCH', body: JSON.stringify({ expected_revision: workspace.revision, ...changes }),
      }),
    onSuccess: (result, changes) => {
      client.setQueryData(key, result)
      void client.invalidateQueries({ queryKey: ['trip-map', tripId] })
      if (changes.notes) { setNote(''); setNoteOpen(false) }
    },
    onError: () => { void client.invalidateQueries({ queryKey: key }) },
  })
  const travelers = trip.travelers?.length
  return <div className={`trip-layout flex h-dvh min-h-0 flex-col overflow-hidden bg-slate-50 lg:flex-row ${resizing ? 'select-none cursor-col-resize' : ''}`}>
    <section {...sidebar} id="trip-sidebar" aria-label="Trip details and chats"
      className="trip-sidebar flex min-h-0 w-full shrink-0 flex-col overflow-y-auto border-b border-slate-200 bg-white p-5 sm:p-6 lg:w-[var(--trip-sidebar-width)] lg:border-b-0">
      <div className="flex items-center gap-3">
        <Link to="/trips" aria-label="Back to trips" className="shrink-0 rounded-full border border-slate-200 p-2 hover:bg-slate-50"><ArrowLeft size={17}/></Link>
        <div className="min-w-0">
          <h1 className="break-words text-xl font-bold tracking-tight">{trip.title ?? 'Trip'}</h1>
          {trip.destination && <p className="mt-1 flex items-center gap-1 text-xs text-slate-500"><MapPin size={14}/>{trip.destination}</p>}
        </div>
      </div>
      <div className="my-5 flex flex-wrap gap-x-4 gap-y-3 rounded-2xl border border-slate-200 bg-slate-50 p-4 text-xs font-medium text-slate-600">
        <p className="flex w-full items-center gap-2"><CalendarDays size={15}/>{when || 'Dates not set'}</p>
        {!!travelers && <p className="flex items-center gap-2"><Users size={15}/>{travelers} {travelers === 1 ? 'traveler' : 'travelers'}</p>}
        {trip.budget != null && <p className="flex items-center gap-2"><Wallet size={15}/>{trip.budget.toLocaleString('vi-VN')} {trip.currency}</p>}
      </div>
      <TripConversations tripId={tripId} userId={userId}/>
    </section>
    <div role="separator" tabIndex={0} aria-label="Resize trip details" aria-orientation="vertical" aria-controls="trip-sidebar"
      {...separator} className="group hidden w-2.5 shrink-0 cursor-col-resize touch-none items-center justify-center border-x border-slate-200 hover:bg-slate-200 lg:flex">
      <span className="h-10 w-0.5 rounded-full bg-slate-400"/>
    </div>
    <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-white">
      <header className="flex flex-wrap items-center justify-between gap-3 px-5 pt-5 sm:px-8">
        <span className="text-sm font-medium text-slate-500">{workspace.activities.length} activities</span>
        <button onClick={() => setNoteOpen(!noteOpen)} className="flex items-center gap-2 rounded-full border border-slate-200 px-4 py-2 text-sm hover:bg-slate-50"><Plus size={15}/>Add note</button>
      </header>
      <nav aria-label="Trip workspace tabs" role="tablist" className="flex shrink-0 gap-6 overflow-x-auto border-b border-slate-200 px-5 sm:px-8">
        {tabs.map((name) => <button key={name} role="tab" aria-selected={tab === name} onClick={() => {
          const next = new URLSearchParams(params)
          next.set('tab', name)
          setParams(next)
        }} className="shrink-0 border-b-2 border-transparent py-4 text-sm font-medium text-slate-500 aria-selected:border-slate-900 aria-selected:text-slate-950">{name}</button>)}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-8">
        {update.isError && <p role="alert" className="mb-3 text-sm text-red-700">Changes could not be saved. Check the latest trip and try again.</p>}
        {noteOpen && <form className="mb-4 flex gap-2" onSubmit={(event) => {
          event.preventDefault()
          if (note.trim()) update.mutate({ notes: [...(workspace.notes ?? []), { id: crypto.randomUUID(), text: note.trim() }] })
        }}>
          <input aria-label="Trip note" maxLength={5000} autoFocus className="min-w-0 flex-1 rounded-xl border p-3" placeholder="Add a trip note" value={note} onChange={(e) => setNote(e.target.value)}/>
          <button disabled={!note.trim() || update.isPending} className="rounded-xl bg-slate-900 px-4 text-sm text-white">Save note</button>
        </form>}
        {workspace.notes?.map((item) => <p className="mb-4 rounded-xl border border-amber-100 bg-amber-50 p-3 text-sm" key={item.id}>{item.text}</p>)}
        {(tab === 'Itinerary' || tab === 'Calendar') && <TripSchedule tripId={tripId} title={trip.title ?? 'Trip'} destination={trip.destination ?? undefined} when={when} initialWorkspace={workspace} generated={trip.saved} tab={tab} />}
        {(tab === 'Ideas' || tab === 'Trip preferences') && <TripCollections duration={duration} key={tab} tab={tab} workspace={workspace} saving={update.isPending} save={update.mutate}/>}
        {tab === 'Map' && <Suspense fallback={<p>Loading map…</p>}><SavedTripMap userId={userId} destination={trip.destination ?? ''} workspace={workspace} saved={trip.saved}/></Suspense>}
      </div>
    </section>
  </div>
}
