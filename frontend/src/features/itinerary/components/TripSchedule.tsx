import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { CalendarBoardRefactored, type CalendarEvent } from './CalendarBoard'
import { LocalItineraryBoard } from './LocalItineraryBoard'
import type { SavedItinerary } from '../services/itineraryService'
import { loadWorkspace, saveActivities, workspaceRequest, type Activity, type Workspace } from '../services/workspaceService'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'

type Props = {
  tripId: string
  title: string
  destination?: string
  when?: string
  tab: 'Calendar' | 'Itinerary'
  initialWorkspace?: Workspace
  generated?: SavedItinerary | null
  startEditing?: boolean
  onStartEditing?: () => void
  onFinishEditing?: () => void
}

const isPersisted = (id: string) => /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i.test(id)
const hour = (time: string) => Number(time.slice(0, 2)) + Number(time.slice(3)) / 60
const clock = (value: number) => {
  const minutes = Math.min(1439, Math.max(0, Math.round(value * 60)))
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`
}

export function TripSchedule({ tripId, title, destination, when = '', tab, initialWorkspace, generated, startEditing, onStartEditing, onFinishEditing }: Props) {
  const userId = useAuthStore((state) => state.user?.id)
  const client = useQueryClient()
  const navigate = useNavigate()
  const persisted = isPersisted(tripId)
  const key = ['trip-workspace', tripId, userId]
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => loadWorkspace(tripId, signal),
    enabled: persisted && Boolean(userId) && !initialWorkspace,
    retry: false,
    initialData: initialWorkspace,
  })
  const [draft, setDraft] = useState<Activity[] | null>(() => startEditing && initialWorkspace
    ? initialWorkspace.activities.map((item) => ({ ...item })) : null)
  const [revision, setRevision] = useState(initialWorkspace?.revision ?? 0)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [selectedPlace, setSelectedPlace] = useState<PlaceDetailSelection | null>(null)
  // Retain a newly created ID if the subsequent save fails, so Retry never creates duplicates.
  const createdTrip = useRef<string | null>(null)
  const saveInFlight = useRef(false)
  const saved = persisted ? query.data : initialWorkspace ?? { trip_id: tripId, revision: 0, activities: [] }

  if (persisted && !userId) return <p role="alert">Sign in to view your schedule.</p>
  if (persisted && query.isPending) return <p role="status">Loading schedule…</p>
  if (persisted && query.isError && !saved) return <div role="alert">Could not load schedule. <button onClick={() => void query.refetch()}>Retry</button></div>
  if (!saved) return null

  const activities = draft ?? saved.activities
  const events: CalendarEvent[] = activities.filter((item) => item.start_time && item.end_time).map((item) => ({
    id: item.id, day: item.day - 1, title: item.name, type: item.category ?? '',
    startHour: hour(item.start_time!), duration: hour(item.end_time!) - hour(item.start_time!),
  }))
  const dates = when.match(/\d{4}-\d{2}-\d{2}/g) ?? []
  const dateCount = dates.length === 2 ? 1 + (Date.parse(dates[1]) - Date.parse(dates[0])) / 86400000 : 0
  const totalDays = Math.max(dateCount, generated?.itinerary.days.length ?? 0, ...activities.map((item) => item.day))
  const openPlace = (item: Activity) => setSelectedPlace({
    placeId: item.place_id, name: item.name, image: item.image ?? undefined, location: destination,
    visit: `Day ${item.day} · ${item.start_time ? `${item.start_time} – ${item.end_time}` : 'All day'}`,
  })
  const edit = () => {
    onStartEditing?.()
    setRevision(saved.revision)
    setDraft(saved.activities.map((item) => ({ ...item })))
    setError('')
    setMessage('')
    setConflict(false)
  }

  const save = async (next = draft, expectedRevision = revision, itinerary = false) => {
    if (itinerary && saveInFlight.current) throw new Error('A schedule save is in progress. Please try again after it finishes.')
    if (!next || saveInFlight.current || (!itinerary && conflict)) return
    saveInFlight.current = true
    setSaving(true)
    setError('')
    try {
      let id = persisted ? tripId : createdTrip.current
      if (!id) {
        const trip = await workspaceRequest<{ trip_id: string }>('/trips', {
          method: 'POST', body: JSON.stringify({ title, destination: destination || null }),
        })
        id = trip.trip_id
        createdTrip.current = id
      }
      const result = await saveActivities(id, expectedRevision, next)
      client.setQueryData(['trip-workspace', id, userId], result)
      void client.invalidateQueries({ queryKey: ['trips'] })
      void client.invalidateQueries({ queryKey: ['saved-trip', id] })
      void client.invalidateQueries({ queryKey: ['trip-map', id] })
      setDraft(null)
      setMessage('Saved. Itinerary is up to date.')
      if (!itinerary) onFinishEditing?.()
      if (!persisted) navigate(`/trips/${id}?tab=${itinerary ? 'Itinerary' : 'Calendar'}`)
    } catch (cause) {
      if (itinerary) {
        const status = cause && typeof cause === 'object' && 'status' in cause ? cause.status : undefined
        if (status === 409) {
          void query.refetch()
          throw new Error('This schedule changed elsewhere. Reload the latest schedule and try again.', { cause })
        }
        throw cause
      }
      const status = cause && typeof cause === 'object' && 'status' in cause ? cause.status : undefined
      setConflict(status === 409)
      setError(status === 409
        ? 'This schedule was changed elsewhere. Your draft is kept. Reload the latest schedule before editing again.'
        : cause && typeof cause === 'object' && 'message' in cause ? String(cause.message) : 'Could not save. Please try again.')
    } finally {
      saveInFlight.current = false
      setSaving(false)
    }
  }

  const reload = async () => {
    setSaving(true)
    try {
      const latest = await loadWorkspace(persisted ? tripId : createdTrip.current!)
      client.setQueryData(key, latest)
      if (!persisted) {
        client.setQueryData(['trip-workspace', latest.trip_id, userId], latest)
        navigate(`/trips/${latest.trip_id}?tab=Calendar`)
      }
      setDraft(null)
      setConflict(false)
      setError('')
      onFinishEditing?.()
    } catch {
      setError('Could not reload. Your draft is kept. Please try again.')
    } finally { setSaving(false) }
  }

  return <div>
    {error && <p role="alert" className="mb-3 text-sm text-red-700">{error}</p>}
    {message && <p role="status" className="mb-3 text-sm text-emerald-700">{message}</p>}
    {tab === 'Calendar' ? <>
      <CalendarBoardRefactored
        when={when} value={events} totalDays={totalDays} editable={draft !== null && !saving && !conflict}
        onOpenEvent={(event) => {
          const item = activities.find((activity) => activity.id === event.id)
          if (item) openPlace(item)
        }}
        onChange={(next) => {
          const moved = new Map(next.map((item) => [item.id, item]))
          setDraft((current) => current?.map((item) => {
            const event = moved.get(item.id)
            return event ? { ...item, day: event.day + 1, start_time: clock(event.startHour), end_time: clock(event.startHour + event.duration) } : item
          }) ?? null)
        }}
        actions={<div className="ml-auto flex gap-2">
          {draft === null ? <button type="button" onClick={edit} className="rounded-lg border px-4 py-2 text-sm">Edit</button> : <>
            <button type="button" disabled={saving || conflict} onClick={() => { setDraft(null); setError(''); onFinishEditing?.() }} className="rounded-lg border px-4 py-2 text-sm disabled:opacity-40">Cancel</button>
            <button type="button" disabled={saving || conflict} onClick={() => void save()} className="rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white disabled:opacity-40">{saving ? 'Saving…' : 'Save'}</button>
            {conflict && <button type="button" disabled={saving} onClick={() => void reload()} className="rounded-lg border px-4 py-2 text-sm">Discard draft & reload</button>}
          </>}
        </div>}
      />
      {!persisted && <p className="mt-3 text-sm text-neutral-500">Save creates this trip in your account.</p>}
      {activities.some((item) => !item.start_time) && <div className="mt-4 rounded-xl border p-4"><h3 className="font-medium">All-day activities</h3>{activities.filter((item) => !item.start_time).map((item) => <p key={item.id} className="mt-2 text-sm"><button type="button" aria-label={`View details for ${item.name}`} aria-haspopup="dialog" onClick={() => openPlace(item)} className="cursor-pointer text-left">Day {item.day} · {item.name}</button></p>)}</div>}
    </> : <LocalItineraryBoard
      duration={when} activities={saved.activities} destination={destination} dayCount={Math.max(1, totalDays)}
      ideas={saved.ideas}
      dayDates={Object.fromEntries(generated?.itinerary.days.map((day) => [day.day, day.date]) ?? [])}
      summary={generated?.itinerary.summary.summary_message}
      onSave={(next) => save(next, saved.revision, true)}
    />}
    {tab === 'Calendar' && selectedPlace && <PlaceDetailPanel key={`${selectedPlace.placeId}-${selectedPlace.name}-${selectedPlace.visit}`} selection={selectedPlace} onClose={() => setSelectedPlace(null)} />}
  </div>
}
