import { lazy, Suspense, useState } from 'react'
import { ChevronDown, MoreHorizontal, Plus, Share2, Users } from 'lucide-react'
import type { Trip } from '../types'
import { Button } from '../../../components/Button'
import { IdeaBoard } from '../../idea'
import { PreferencesBoard } from '../../itinerary'
import { TripSchedule } from '../../itinerary/components/TripSchedule'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { loadWorkspace, workspaceRequest, type Workspace, type WorkspaceChanges } from '../../itinerary/services/workspaceService'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { TripActions, type TripAction } from './TripActions'
import { TripNoteComposer } from './TripNoteComposer'

type Tab = 'Ideas' | 'Itinerary' | 'Trip preferences' | 'Calendar' | 'Map'
const tabs: Tab[] = ['Itinerary', 'Ideas', 'Trip preferences', 'Calendar', 'Map']
const SavedTripMap = lazy(() => import('./TripMapPanel').then((module) => ({ default: module.SavedTripMap })))

type Props = { trip: Trip; generated?: SavedItinerary | null; duration?: number; canManage?: boolean }

export function TripWorkspace({ trip, generated, duration, canManage = true }: Props) {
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
      {tab === 'Map' && <Suspense fallback={<p role="status">Đang tải bản đồ…</p>}><SavedTripMap destination={trip.destination} workspace={workspace} userId={userId}/></Suspense>}
    </div>
  </section>
}
