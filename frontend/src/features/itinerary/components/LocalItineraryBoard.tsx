import { useRef, useState } from 'react'
import {
  ArrowUpDown,
  MoreHorizontal,
  Route,
} from 'lucide-react'
import { AddPlaceModal } from './AddPlaceModal'
import { ItineraryDay } from './ItineraryDay'
import { imageUrl, initialStops, type Stop } from '../data'
import { PlaceDetailPanel, type PlaceDetailSelection } from '../../place/components/PlaceDetailPanel'
import { catalogPrice } from '../../place/services/catalogAdapters'
import type { Activity, TripIdea } from '../services/workspaceService'

type Props = {
  duration: string
  showSampleData?: boolean
  activities?: Activity[]
  onSave?: (activities: Activity[]) => Promise<void>
  destination?: string
  dayCount?: number
  dayDates?: Record<number, string | null>
  summary?: string
  ideas?: TripIdea[]
}

function addOneHour(time: string) {
  const [hour, minute] = time.split(':').map(Number)

  const end = new Date(2000, 0, 1, hour, minute + 60)

  return `${String(end.getHours()).padStart(2, '0')}:${String(
    end.getMinutes(),
  ).padStart(2, '0')}`
}

export function LocalItineraryBoard({ duration, showSampleData = true, activities, onSave, destination, dayCount, dayDates, summary, ideas }: Props) {
  const [localStops, setLocalStops] = useState(showSampleData ? initialStops : [])
  const stops: Stop[] = activities ? activities.map((item) => ({
    id: item.id, place_id: item.place_id, day: item.day, name: item.name, start: item.start_time ?? '',
    end: item.end_time ?? '', image: item.image ?? '', distance: '',
    details: [
      item.category?.replaceAll('_', ' '),
      item.price != null && (item.catalog_price?.min !== item.price || item.catalog_price.max !== item.price)
        ? `${item.price.toLocaleString('vi-VN')} ${item.currency ?? 'VND'}`
        : catalogPrice(item.catalog_price),
    ].filter(Boolean).join(' · '),
  })) : localStops
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const savingRef = useRef(false)
  const [editing, setEditing] = useState<Stop | null>(null)
  const [selectedPlace, setSelectedPlace] = useState<PlaceDetailSelection | null>(null)

  async function persist(next: Stop[], commentUpdate?: { id: string; text: string }) {
    if (savingRef.current) return false
    savingRef.current = true
    setSaving(true)
    setSaveError('')
    try {
      if (onSave) {
        const previous = new Map(activities?.map((item) => [item.id, item]))
        await onSave(next.map((stop) => {
          const original = previous.get(stop.id)
          return {
            ...original, id: stop.id, place_id: stop.place_id, day: stop.day, name: stop.name,
            start_time: stop.start || null, end_time: stop.end || null,
            image: stop.image || null,
            comments: commentUpdate?.id === stop.id
              ? [...(original?.comments ?? []), { id: crypto.randomUUID(), text: commentUpdate.text }]
              : original?.comments ?? [],
          }
        }))
      } else {
        setLocalStops(next)
        if (commentUpdate) setLocalComments((items) => ({ ...items, [commentUpdate.id]: [...(items[commentUpdate.id] ?? []), commentUpdate.text] }))
      }
      return true
    } catch (cause) {
      setSaveError(cause && typeof cause === 'object' && 'message' in cause ? String(cause.message) : 'Could not save. Please try again.')
      return false
    } finally { savingRef.current = false; setSaving(false) }
  }

  const [showDistances, setShowDistances] = useState(true)

  const [menu, setMenu] = useState<string | null>(null)

  const [commentFor, setCommentFor] = useState<string | null>(null)

  const [localComments, setLocalComments] = useState<Record<string, string[]>>({})

  const comments = activities ? Object.fromEntries(activities.map((item) => [item.id, (item.comments ?? []).map((note) => note.text)])) : localComments

  const [commentDraft, setCommentDraft] = useState('')

  const [addDay, setAddDay] = useState<number | null>(null)

  const [savedPlaces] = useState<string[]>([])

  function openAddPlace(day: number) {
    setAddDay(day)
    setMenu(null)
  }

  async function addStop(name: string, image = '', time = '15:00', placeId?: string | null) {
    if (addDay === null) return
    const start = time.includes('T') ? time.split('T')[1].slice(0, 5) : time
    const end = start >= '23:00' ? '23:59' : addOneHour(start)
    if (await persist([...stops, {
      id: crypto.randomUUID(), place_id: placeId, day: addDay, name, start, end, distance: '', image,
    }])) setAddDay(null)
  }

  async function addComment(stopId: string) {
    const text = commentDraft.trim()
    if (text && await persist(stops, { id: stopId, text })) setCommentDraft('')
  }

  async function removeStop(stopId: string) {
    if (await persist(stops.filter((stop) => stop.id !== stopId))) {
      setMenu(null)
      if (commentFor === stopId) setCommentFor(null)
    }
  }

  function editStop(stopId: string) {
    setEditing({ ...stops.find((stop) => stop.id === stopId)! })
    setMenu(null)
  }

  async function moveStop(stopId: string, direction: 'previous' | 'next') {
    if (await persist(stops.map((stop) => stop.id === stopId ? {
      ...stop, day: Math.max(1, Math.min(totalDays, stop.day + (direction === 'previous' ? -1 : 1))),
    } : stop))) setMenu(null)
  }

  async function sortByStartTime() {
    if (await persist([...stops].sort((left, right) => left.start.localeCompare(right.start)))) setMenu(null)
  }

  const totalDays = Math.max(
    dayCount ?? (activities ? 1 : 4),
    ...stops.map((stop) => stop.day),
  )

  return (
    <section aria-label="Itinerary" className="mx-auto w-full max-w-5xl">
      {saveError && <p role="alert" className="mb-4 text-sm text-red-700">{saveError}</p>}
      {saving && <p role="status" className="mb-4 text-sm text-neutral-500">Saving...</p>}
      <fieldset disabled={saving} className="min-w-0 border-0 p-0">
      {/* Header */}
      <header className="mb-8">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="mb-2 text-xs font-medium uppercase tracking-[0.16em] text-neutral-400">
              Your trip
            </p>

            <h2 className="text-3xl font-semibold tracking-tight text-neutral-950">
              Itinerary
            </h2>

            <p className="mt-1.5 text-sm text-neutral-500">
              {duration}
            </p>
          </div>

          {/* Header actions */}
          <div className="relative flex items-center gap-2">
            <button
              type="button"
              onClick={() =>
                setShowDistances((value) => !value)
              }
              className={`inline-flex h-10 items-center gap-2 rounded-full border px-4 text-sm font-medium transition ${
                showDistances
                  ? 'border-neutral-950 bg-neutral-950 text-white'
                  : 'border-neutral-200 bg-white text-neutral-600 hover:border-neutral-400'
              }`}
            >
              <Route size={15} />

              <span>Distances</span>

              <span
                className={`rounded-full px-1.5 py-0.5 text-[10px] ${
                  showDistances
                    ? 'bg-white/15 text-white'
                    : 'bg-neutral-100 text-neutral-500'
                }`}
              >
                {showDistances ? 'On' : 'Off'}
              </span>
            </button>

            <button
              type="button"
              aria-label="Itinerary actions"
              onClick={() =>
                setMenu(menu === 'all' ? null : 'all')
              }
              className={`grid h-10 w-10 place-items-center rounded-full border transition ${
                menu === 'all'
                  ? 'border-neutral-300 bg-neutral-100'
                  : 'border-neutral-200 bg-white hover:bg-neutral-50'
              }`}
            >
              <MoreHorizontal size={18} />
            </button>

            {menu === 'all' && (
              <div className="absolute right-0 top-12 z-30 w-48 rounded-xl border border-neutral-200 bg-white p-1.5 shadow-lg">
                <button
                  type="button"
                  onClick={sortByStartTime}
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm text-neutral-700 transition hover:bg-neutral-50"
                >
                  <ArrowUpDown size={15} />

                  <span>Sort by start time</span>
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Summary */}
        <div className="mt-6 flex items-center gap-3 rounded-2xl border border-neutral-200 bg-neutral-50 px-4 py-3">
          <div className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-white shadow-sm">
            <Route
              size={16}
              className="text-neutral-600"
            />
          </div>

          <div>
            <p className="text-sm font-medium text-neutral-800">
              {stops.length} stops planned
            </p>

            <p className="text-xs text-neutral-500">
              Your itinerary across {totalDays} days
            </p>
          </div>
        </div>
      </header>

      {summary && <p className="mb-6 whitespace-pre-wrap text-sm text-neutral-600">{summary}</p>}
      {/* Days */}
      <div>
        {Array.from({ length: totalDays }, (_, index) => index + 1).map((day) => (
          <ItineraryDay
            key={day}
            day={day}
            totalDays={totalDays}
            destination={destination ?? (activities ? '' : 'Da Lat, Vietnam')}
            date={dayDates && day in dayDates ? dayDates[day] ?? 'chưa cung cấp' : undefined}
            stops={stops.filter(
              (stop) => stop.day === day,
            )}
            showDistances={showDistances}
            activeMenu={menu}
            activeComment={commentFor}
            comments={comments}
            commentDraft={commentDraft}
            onOpenStop={(stop) => setSelectedPlace({
              placeId: stop.place_id, name: stop.name,
              image: stop.image ? imageUrl(stop.image) : undefined,
              location: destination, details: stop.details,
              visit: `Day ${stop.day} · ${stop.start ? `${stop.start} – ${stop.end}` : 'All day'}`,
            })}
            onOpenAddPlace={openAddPlace}
            onToggleMenu={(stopId) =>
              setMenu(
                menu === stopId ? null : stopId,
              )
            }
            onRemoveStop={removeStop}
            onToggleComment={(stopId) => {
              setCommentFor(
                commentFor === stopId
                  ? null
                  : stopId,
              )

              setMenu(null)
            }}
            onCommentDraftChange={setCommentDraft}
            onAddComment={addComment}
            onEditStop={editStop}
            onMoveStop={moveStop}
          />
        ))}
      </div>

      {/* Add Place Modal */}
      <AddPlaceModal
        day={addDay}
        savedPlaces={savedPlaces}
        onClose={() => setAddDay(null)}
        onAddPlace={addStop}
        error={saveError}
        sampleData={activities === undefined}
        activityPlaces={ideas ?? []}
        destination={destination}
      />
      {editing && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/45 p-4">
        <form role="dialog" aria-modal="true" aria-labelledby="edit-stop-title" className="w-full max-w-lg space-y-4 rounded-[20px] bg-white p-6 shadow-2xl" onSubmit={async (event) => {
          event.preventDefault()
          if (await persist(stops.map((stop) => stop.id === editing.id ? editing : stop))) setEditing(null)
        }}>
          <h3 id="edit-stop-title" className="text-xl font-semibold">Edit details</h3>
          <label className="block text-sm">Place name<input required maxLength={250} value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} className="mt-1 w-full rounded-xl border p-3" /></label>
          <label className="block text-sm">Day<input required type="number" min={1} max={totalDays} value={editing.day} onChange={(e) => setEditing({ ...editing, day: Number(e.target.value) })} className="mt-1 w-full rounded-xl border p-3" /></label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!editing.start} onChange={(e) => setEditing({ ...editing, start: e.target.checked ? '' : '09:00', end: e.target.checked ? '' : '10:00' })} />All day</label>
          {editing.start && <div className="flex gap-4">
            <label className="min-w-0 flex-1 text-sm">Start time<input required type="time" value={editing.start} onChange={(e) => setEditing({ ...editing, start: e.target.value })} className="mt-1 w-full rounded-xl border p-3" /></label>
            <label className="min-w-0 flex-1 text-sm">End time<input required type="time" min={editing.start} value={editing.end} onChange={(e) => setEditing({ ...editing, end: e.target.value })} className="mt-1 w-full rounded-xl border p-3" /></label>
          </div>}
          {saveError && <p role="alert" className="text-sm text-red-700">{saveError}</p>}
          <div className="flex justify-end gap-2"><button type="button" onClick={() => setEditing(null)} className="rounded-full border px-4 py-2 text-sm">Cancel</button><button disabled={!editing.name.trim() || (!!editing.start && editing.end <= editing.start)} className="rounded-full bg-neutral-950 px-4 py-2 text-sm text-white disabled:opacity-40">Save</button></div>
        </form>
      </div>}
      </fieldset>
      {selectedPlace && <PlaceDetailPanel key={`${selectedPlace.placeId}-${selectedPlace.name}-${selectedPlace.visit}`} selection={selectedPlace} onClose={() => setSelectedPlace(null)} />}
    </section>
  )
}
