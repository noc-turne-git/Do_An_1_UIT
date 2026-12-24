import { lazy, Suspense, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { ItineraryBoard, PreferencesBoard } from '../../itinerary'
import { TripSchedule } from '../../itinerary/components/TripSchedule'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { loadWorkspace, workspaceRequest, type Workspace, type WorkspaceChanges } from '../../itinerary/services/workspaceService'
import type { Trip } from '../types'
import { SavedCalendar, SavedPreferences } from './SavedTripTabs'

const SavedItineraryMap = lazy(() => import('./TripMapPanel').then((module) => ({ default: module.SavedItineraryMap })))
const SavedTripMap = lazy(() => import('./TripMapPanel').then((module) => ({ default: module.SavedTripMap })))
const tripUuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i
type Tab = 'Itinerary' | 'Calendar' | 'Trip preferences' | 'Map'
type EditableTab = Exclude<Tab, 'Map'>

export function SavedTripSection({ trip, saved, tab }: { trip: Trip; saved: SavedItinerary; tab: Tab }) {
  const userId = useAuthStore((state) => state.user?.id)
  const client = useQueryClient()
  const key = ['trip-workspace', trip.id, userId]
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => loadWorkspace(trip.id, signal),
    enabled: tripUuid.test(trip.id) && Boolean(userId),
    refetchOnMount: false,
    retry: false,
  })
  const workspace = query.data
  const [editing, setEditing] = useState<Partial<Record<EditableTab, boolean>>>({})
  const setEditor = (section: EditableTab, open: boolean) => setEditing((current) => ({ ...current, [section]: open }))
  const update = useMutation({
    mutationFn: (changes: WorkspaceChanges) => workspaceRequest<Workspace>(`/trips/${trip.id}/workspace`, {
      method: 'PATCH', body: JSON.stringify({ expected_revision: workspace!.revision, ...changes }),
    }),
    onSuccess: (result) => { client.setQueryData(key, result) },
    onError: () => { void client.invalidateQueries({ queryKey: key }) },
  })
  const edit = <button type="button" disabled={!workspace || !userId} onClick={() => { if (tab !== 'Map') setEditor(tab, true) }}
    className="rounded-lg border px-4 py-2 text-sm disabled:opacity-40">Edit</button>
  const manual = workspace?.has_activity_overrides === true

  return <>
    {query.isError && <p role="alert" className="mb-3 text-sm text-red-700">
      Could not load the latest trip for editing. <button type="button" className="underline" onClick={() => void query.refetch()}>Try again</button>
    </p>}
    {workspace && (editing.Calendar || (tab === 'Calendar' && manual)) && <div hidden={tab !== 'Calendar'}>
      <TripSchedule tripId={trip.id} title={trip.name} destination={trip.destination} when={trip.when}
        tab="Calendar" initialWorkspace={workspace} generated={saved} startEditing={editing.Calendar}
        onStartEditing={() => setEditor('Calendar', true)} onFinishEditing={() => setEditor('Calendar', false)} />
    </div>}
    {tab === 'Calendar' && !editing.Calendar && !manual && <SavedCalendar {...saved} actions={edit} />}
    {tab === 'Itinerary' && (workspace && (manual || editing.Itinerary)
      ? <>
        {editing.Itinerary && <div className="mb-4 flex justify-end">
          <button type="button" onClick={() => setEditor('Itinerary', false)} className="rounded-lg border px-4 py-2 text-sm">Done</button>
        </div>}
        <TripSchedule tripId={trip.id} title={trip.name} destination={trip.destination} when={trip.when}
          tab="Itinerary" initialWorkspace={workspace} generated={saved} />
      </>
      : <ItineraryBoard {...saved} actions={edit} />)}
    {tab === 'Trip preferences' && <div className="space-y-6">
      <SavedPreferences {...saved} actions={editing['Trip preferences']
        ? <button type="button" disabled={update.isPending} onClick={() => setEditor('Trip preferences', false)} className="rounded-lg border px-4 py-2 text-sm">Done</button>
        : edit} />
      {update.isError && <p role="alert" className="text-sm text-red-700">Changes could not be saved. Check the latest trip and try again.</p>}
      {workspace && editing['Trip preferences']
        ? <PreferencesBoard items={workspace.preferences ?? []} saving={update.isPending} save={update.mutate} showHeading={false} />
        : (workspace?.preferences ?? []).filter((item) => item.status !== 'dismissed').map((item) =>
          <p key={item.id} className="rounded-2xl border border-neutral-200 p-4 text-sm">{item.text}</p>)}
    </div>}
    {tab === 'Map' && <Suspense fallback={<p role="status">Đang tải bản đồ…</p>}>
      {manual && workspace && userId
        ? <SavedTripMap destination={trip.destination} workspace={workspace} userId={userId} saved={saved} />
        : <SavedItineraryMap {...saved} destination={trip.destination} />}
    </Suspense>}
  </>
}
