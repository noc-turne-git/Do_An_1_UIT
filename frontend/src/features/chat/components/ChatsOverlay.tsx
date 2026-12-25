import { useState } from 'react'
import { MessageSquarePlus, MapPlus, MapPin, Search } from 'lucide-react'
import { useConversations } from '../services/useConversations'
import { useTrips } from '../../trip'
import { useSearchParams } from 'react-router-dom'
import { ConversationActions } from './ConversationActions'
import { TripManagementActions } from '../../trip/components/TripManagementActions'
import { CardCover } from '../../trip/components/CardCover'
import { useAuthStore } from '../../auth/store/useAuthStore'

export function ChatsOverlay({
  onNavigate,
}: {
  onNavigate: (to: string) => void
}) {
  // =========================
  // 1. Search state
  // =========================

  const [query, setQuery] = useState('')
  const userId = useAuthStore((state) => state.user?.id)

  // =========================
  // 2. Get trips
  // =========================

  const { data: conversations = [], isLoading, isError } = useConversations()
  const { data: trips = [], isLoading: tripsLoading, isError: tripsError } = useTrips()
  const [params] = useSearchParams()
  const activeConversation = params.get('conversation_id') ?? params.get('chatTrip')

  // =========================
  // 3. Get chats from all trips
  // =========================

  const chats = conversations.filter((chat) =>
    `${chat.title} ${chat.trip_title ?? ''}`.toLowerCase().includes(query.toLowerCase()),
  )

  // =========================
  // 4. Filter trips
  // =========================

  const visibleTrips = trips.filter((trip) =>
    trip.name.toLowerCase().includes(query.toLowerCase()),
  )

  // =========================
  // 5. UI
  // =========================

  return (
    <div className="flex h-full flex-col overflow-y-auto p-5">
      {/* =========================
          Search
          ========================= */}

      <div className="relative">
        <Search className="absolute left-3 top-4 h-4 w-4 text-neutral-800" />

        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label="Search trips and chats"
          placeholder="Search..."
          className="w-full rounded-xl bg-neutral-200 py-3 pl-9 pr-3 text-sm outline-none transition-colors focus:border focus:border-neutral-800 focus:bg-white"
        />
      </div>

      {/* =========================
          Actions
          ========================= */}

      <div className="my-4 flex flex-col gap-1">
        {/* New chat */}

        <button
          onClick={() => onNavigate('/chats')}
          className="group flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-md font-semibold text-neutral-900 transition-colors hover:bg-neutral-200"
        >
          <span className="grid h-6 w-6 shrink-0 place-items-center rounded-lg text-neutral-600">
            <MessageSquarePlus
              aria-hidden="true"
              className="h-5 w-5"
            />
          </span>

          <span>New chat</span>
        </button>

        {/* New trip */}

        <button
          onClick={() => onNavigate('/chats?newTrip=1')}
          className="group flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-md font-semibold text-neutral-900 transition-colors hover:bg-neutral-200"
        >
          <span className="grid h-6 w-6 shrink-0 place-items-center rounded-lg text-neutral-600">
            <MapPlus
              aria-hidden="true"
              className="h-5 w-5"
            />
          </span>

          <span>New trip</span>
        </button>
      </div>
      {isError && <p role="alert" className="text-xs text-red-600">Could not load chats. Please try again.</p>}
      {isLoading && <p role="status" className="text-xs text-neutral-500">Loading…</p>}

      {/* =========================
          Trips
          ========================= */}

      <h2 className="mb-2 mt-3 text-xs font-semibold uppercase tracking-wider text-neutral-500">
        Trips
      </h2>

      {visibleTrips.map((trip) => (
        <div key={trip.id} className="flex items-center rounded-xl pr-2 hover:bg-neutral-200">
        <button
          onClick={() => onNavigate(`/trips/${trip.id}`)}
          className="group flex min-w-0 flex-1 items-center gap-3 rounded-xl px-3 py-2 text-left text-md font-semibold text-neutral-900 transition-colors hover:bg-neutral-200"
        >
          {/* Trip image */}

          <span className="h-9 w-9 shrink-0 overflow-hidden rounded-lg bg-emerald-50 text-emerald-700">
            <CardCover
              trip={trip}
              className="h-full w-full object-cover"
              fallback={<span className="grid h-full w-full place-items-center"><MapPin size={18} aria-hidden="true" /></span>}
            />
          </span>

          {/* Trip name */}

          <span className="truncate">{trip.name}</span>
        </button>
        {trip.ownerId === userId && userId && <TripManagementActions trip={trip} onDeleted={() => {
          if (conversations.some((chat) => chat.trip_id === trip.id && chat.conversation_id === activeConversation)) onNavigate('/chats')
        }} />}
        </div>
      ))}
      {tripsError && <p role="alert" className="px-3 py-2 text-xs text-red-600">Could not load trips.</p>}
      {tripsLoading && <p role="status" className="px-3 py-2 text-xs text-neutral-500">Loading trips…</p>}
      {!tripsLoading && !tripsError && !visibleTrips.length && <p className="px-3 py-2 text-xs text-neutral-500">No saved trips yet</p>}

      {/* =========================
          Chats
          ========================= */}

      <h2 className="mb-2 mt-6 text-xs font-semibold uppercase tracking-wider text-neutral-500">
        Chats
      </h2>

      {chats.map((chat) => (
        <div key={chat.conversation_id} className="flex items-center rounded-xl px-2 hover:bg-neutral-100">
          <button type="button" onClick={() => onNavigate(`/chats?conversation_id=${chat.conversation_id}`)}
            className="min-w-0 flex-1 px-1 py-2 text-left">
            <span className="block truncate text-md font-semibold text-neutral-900">
              {chat.title}
            </span>

            {chat.saved_itinerary_id && (
              <span className="mt-1 block text-xs font-normal text-neutral-500">
                {chat.trip_title}
              </span>
            )}
          </button>
          <ConversationActions conversationId={chat.conversation_id} title={chat.title}
            onDeleted={() => { if (activeConversation === chat.conversation_id) onNavigate('/chats') }} />
        </div>
      ))}
      {!isLoading && !chats.length && <p className="px-3 py-2 text-xs text-neutral-500">No chats yet</p>}
    </div>
  )
}
