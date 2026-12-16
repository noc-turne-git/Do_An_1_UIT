import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { workspaceRequest } from '../../itinerary/services/workspaceService'
import { useAuthStore } from '../../auth/store/useAuthStore'
import type { TripMapResponse } from '../../trip/components/TripMapPanel'
import { IdeaCard } from './IdeaCard'
import { DetailsModal, IdeaForm, ItineraryModal, Modal } from './IdeaModals'
import type { Idea, IdeaAction, IdeaBoardProps, IdeaDialog } from './ideaTypes'

export function IdeaBoard({ workspace, save, saving, duration }: IdeaBoardProps) {
  const ideas = workspace.ideas ?? []
  const userId = useAuthStore((state) => state.user?.id)
  const { data: catalog } = useQuery({
    queryKey: ['trip-map', workspace.trip_id, userId, workspace.revision],
    queryFn: ({ signal }) => workspaceRequest<TripMapResponse>('/trips/' + workspace.trip_id + '/map', { signal }),
    enabled: !!userId && ideas.some((idea) => !!idea.place_id),
  })
  const [filter, setFilter] = useState('All types')
  const [openMenu, setOpenMenu] = useState<string | null>(null)
  const [dialog, setDialog] = useState<IdeaDialog>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [type, setType] = useState('Attraction')
  const [price, setPrice] = useState('')
  const [currency, setCurrency] = useState('VND')
  const [image, setImage] = useState('')
  const [day, setDay] = useState('Day 1')
  const [allDay, setAllDay] = useState(false)

  const visibleIdeas = ideas.filter((idea) => filter === 'All types' || idea.category === filter)
  const ideaTypes = [...new Set(ideas.flatMap((idea) => idea.category ? [idea.category] : []))]
  const selectedIdea = ideas.find((idea) => idea.id === selectedId)

  const closeDialog = () => setDialog(null)

  const openAddDialog = () => {
    setSelectedId(null)
    setName('')
    setType('Attraction')
    setPrice('')
    setCurrency('VND')
    setImage('')
    setDialog('add')
  }

  const openEditDialog = (idea: Idea) => {
    setSelectedId(idea.id)
    setName(idea.name)
    setType(idea.category ?? '')
    setPrice(idea.price == null ? '' : String(idea.price))
    setCurrency(idea.currency ?? 'VND')
    setImage(idea.image ?? '')
    setDialog('edit')
  }

  const openDetailsDialog = (idea: Idea) => {
    setSelectedId(idea.id)
    setDialog('details')
  }

  const openItineraryDialog = (idea: Idea) => {
    setSelectedId(idea.id)
    setDay('Day 1')
    setAllDay(false)
    setDialog('itinerary')
  }

  const saveIdea = () => {
    const cleanName = name.trim()
    if (!cleanName) return

    if (saving) return
    const details: Idea = {
      ...selectedIdea, id: selectedIdea?.id ?? crypto.randomUUID(),
      name: cleanName, category: type.trim() || null, image: image.trim() || null,
      price: price === '' ? null : Number(price), currency,
    }
    const next = selectedIdea ? ideas.map((idea) => idea.id === selectedId ? details : idea) : [...ideas, details]
    save({ ideas: next }, { onSuccess: closeDialog })
  }

  const toggleSaved = (id: string) => {
    if (!saving) save({ ideas: ideas.map((item) => item.id === id ? { ...item, favorite: !item.favorite } : item) })
  }

  const handleAction = (action: IdeaAction, idea: Idea) => {
    setOpenMenu(null)

    switch (action) {
      case 'itinerary':
        openItineraryDialog(idea)
        break
      case 'edit':
        openEditDialog(idea)
        break
      case 'details':
        openDetailsDialog(idea)
        break
      case 'delete':
        if (!saving) save({ ideas: ideas.filter((item) => item.id !== idea.id) })
        break
    }
  }

  const confirmItinerary = (start: string, end: string) => {
    if (!selectedIdea || saving) return
    const activity = {
      ...selectedIdea, id: crypto.randomUUID(), day: Number(day.slice(4)),
      start_time: allDay ? null : start, end_time: allDay ? null : end,
    }
    save({ activities: [...workspace.activities, activity] }, { onSuccess: closeDialog })
  }

  return (
    <section>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-2xl font-semibold tracking-tight">Ideas</h2>
          <p className="mt-1 text-sm text-neutral-500">
            {visibleIdeas.length} {visibleIdeas.length === 1 ? 'item' : 'items'}
          </p>
        </div>

        <div className="flex gap-2">
          <button onClick={openAddDialog} className="rounded-full bg-neutral-950 px-4 py-2 text-sm font-medium text-white">＋ Add</button>
          <select
            aria-label="Filter ideas by type"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            className="rounded-full border border-neutral-200 bg-white px-4 py-2 text-sm"
          >
            <option>All types</option>
            {ideaTypes.map((ideaType) => <option key={ideaType}>{ideaType}</option>)}
          </select>
        </div>
      </header>

      {visibleIdeas.length === 0 && <p className="mb-5 rounded-xl border border-dashed border-neutral-200 p-6 text-center text-sm text-neutral-500">No ideas yet. Add a place or activity for this trip.</p>}

      <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
        {visibleIdeas.map((idea) => (
          <IdeaCard
            key={idea.id}
            idea={idea}
            rating={idea.place_id ? catalog?.place_details?.[idea.place_id]?.rating : null}
            minutes={idea.place_id ? catalog?.place_details?.[idea.place_id]?.minutes : null}
            liked={!!idea.favorite}
            menuOpen={openMenu === idea.id}
            onViewDetails={() => openDetailsDialog(idea)}
            onToggleLike={() => toggleSaved(idea.id)}
            onToggleMenu={() => setOpenMenu((current) => current === idea.id ? null : idea.id)}
            onAction={(action) => handleAction(action, idea)}
          />
        ))}
      </div>

      {selectedIdea && dialog === 'details' && (
        <Modal onClose={closeDialog}>
          <DetailsModal
            idea={selectedIdea}
            onClose={closeDialog}
            onAddToItinerary={() => openItineraryDialog(selectedIdea)}
          />
        </Modal>
      )}

      {selectedIdea && dialog === 'itinerary' && (
        <Modal onClose={closeDialog}>
          <ItineraryModal
            idea={selectedIdea}
            saving={saving}
            duration={duration}
            day={day}
            allDay={allDay}
            onDayChange={setDay}
            onAllDayChange={setAllDay}
            onConfirm={confirmItinerary}
            onClose={closeDialog}
          />
        </Modal>
      )}

      {(dialog === 'add' || (dialog === 'edit' && selectedIdea)) && (
        <Modal onClose={closeDialog}>
          <IdeaForm
            mode={dialog === 'edit' ? 'edit' : 'add'}
            name={name}
            type={type}
            price={price}
            currency={currency}
            image={image}
            onPriceChange={setPrice}
            onCurrencyChange={setCurrency}
            onImageChange={setImage}
            onNameChange={setName}
            onTypeChange={setType}
            saving={saving}
            onSave={saveIdea}
            onClose={closeDialog}
          />
        </Modal>
      )}
    </section>
  )
}
