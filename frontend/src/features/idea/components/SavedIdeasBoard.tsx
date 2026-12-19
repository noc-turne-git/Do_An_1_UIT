import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Bookmark, Plus } from 'lucide-react'
import { PlaceCard } from '../../place/components/PlaceCard'
import { useSavedPlaceCollection } from '../../place/hooks/usePlaces'

export function SavedIdeasBoard({ conversationId, onPlanWithIdea }: {
  conversationId?: string
  onPlanWithIdea?: (prompt: string) => void
}) {
  const { places, toggleSaved, isLoading, isError } = useSavedPlaceCollection()
  const [filter, setFilter] = useState('All types')
  const navigate = useNavigate()
  const categories = Array.from(new Set(places.map((place) => place.category)))
  const visible = places.filter((place) => filter === 'All types' || place.category === filter)
  return (
    <section>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-2xl font-semibold tracking-tight">Ideas</h2>
          <p className="mt-1 text-sm text-neutral-500">{visible.length} {visible.length === 1 ? 'saved place' : 'saved places'}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link to="/explore" className="inline-flex items-center gap-1 rounded-full bg-neutral-950 px-4 py-2 text-sm font-medium text-white">
            <Plus size={16} /> Add places
          </Link>
          <select aria-label="Filter ideas by type" value={filter} onChange={(event) => setFilter(event.target.value)}
            className="rounded-full border border-neutral-200 bg-white px-4 py-2 text-sm">
            <option>All types</option>
            {categories.map((category) => <option key={category}>{category}</option>)}
          </select>
        </div>
      </header>
      {isLoading ? <p role="status" className="text-sm text-neutral-500">Loading saved places…</p>
        : isError ? <p role="alert" className="text-sm text-red-600">Could not load saved places.</p>
        : visible.length === 0 ? <div className="rounded-2xl border border-dashed border-neutral-200 p-8 text-center text-sm text-neutral-500">
          <Bookmark className="mx-auto mb-3" size={24} />
          {places.length ? 'No saved places match this type.' : 'Save places from Explore to see them here.'}
        </div> : (
          <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
            {visible.map((place) => (
              <div key={place.id}>
                <PlaceCard place={place} saved onToggleSaved={() => toggleSaved(place.id)} />
                {conversationId && <button type="button" className="mt-2 flex w-full items-center justify-center gap-1 rounded-full border border-neutral-200 px-3 py-2 text-sm font-medium hover:bg-neutral-50"
                  onClick={() => {
                    const prompt = `Hãy bổ sung địa điểm ${place.name} (${place.location}) vào lịch trình chuyến đi nếu phù hợp.`
                    if (onPlanWithIdea) onPlanWithIdea(prompt)
                    else navigate(`/chats?conversation_id=${conversationId}`, { state: { draftPrompt: prompt } })
                  }}>
                  <Plus size={15} /> Add to itinerary
                </button>}
              </div>
            ))}
          </div>
        )}
    </section>
  )
}
