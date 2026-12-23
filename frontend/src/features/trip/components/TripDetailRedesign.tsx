import { memo, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTripResize } from '../hooks/useTripResize'
import { ArrowLeft, MoreHorizontal, Send, Sparkles, Pencil, Star, Trash2 } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { useUpdateTrip } from '../hooks/useTrips'
import { useTripConversations } from '../hooks/useTripConversations'
import { toTrip } from '../services/tripService'
import type { SavedTrip } from '../../itinerary/services/itineraryService'
import { workspaceRequest, type Workspace } from '../../itinerary/services/workspaceService'
import { EditableTripWorkspace as TripWorkspace } from './TripWorkspace'
import { TripFieldModals } from './TripFieldModals'
import type { TripField } from './tripFieldModalTypes'
import type { ChatMessage, FavoriteAnswer, FavoriteCard } from '../../chat/services/chatApi'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { travelPreferenceCards } from '../../chat/services/travelPreferenceInteraction'
import { TravelPreferencesManagementCard } from '../../chat/components/TravelPreferencesManagementCard'
import { TripPreferenceSuggestionCard, NextTripOfferCard } from '../../chat/components/TripPreferenceCards'
import type { PreferenceInteraction } from '../../chat/services/useChatTurn'
import { FavoriteConfirmationCard } from '../../chat/components/FavoriteConfirmationCard'
import { favoriteCardsByMessage } from '../../chat/services/favoriteInteraction'

type Props = { trip: SavedTrip; tripId: string; userId: string; workspace: Workspace }

const TripWorkspacePanel = memo(TripWorkspace)

const TripChatMessages = memo(function TripChatMessages({ chatId, messages, pending, sending, answerFavorite, answerPreference, revision }: {
  chatId: string
  messages?: ChatMessage[]
  pending: ChatMessage | null
  sending: boolean
  revision?: number
  answerPreference: (interaction: PreferenceInteraction, revision: number) => void
  answerFavorite: (card: FavoriteCard, decision: FavoriteAnswer['decision']) => void
}) {
  const listRef = useRef<HTMLDivElement>(null)
  const lastMessageId = pending?.message_id ?? messages?.at(-1)?.message_id
  const favoriteCards = favoriteCardsByMessage(messages ?? [])
  const preferenceCards = travelPreferenceCards(messages ?? [])
  const travelMemoryEnabled = useAuthStore(state => !Object.hasOwn(state.preferences ?? {}, 'longTermMemory') || state.preferences?.longTermMemory === true)

  useLayoutEffect(() => {
    const list = listRef.current
    if (list) list.scrollTop = list.scrollHeight
  }, [chatId, lastMessageId])

  return (
    <div ref={listRef} className="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain">
      {[...(messages ?? []), ...(pending ? [pending] : [])].map((message) => {
        const favoriteCard = favoriteCards.get(message.message_id)
        const managementCard = preferenceCards.management.get(message.message_id)
        const suggestionCard = preferenceCards.suggestions.get(message.message_id)
        const nextTripCard = preferenceCards.nextTrip.get(message.message_id)
        return (
          <div key={message.message_id} className={`max-w-[92%] rounded-2xl p-3 text-sm ${
            message.role === 'user' ? 'ml-auto bg-slate-900 text-white' : 'bg-slate-100 text-slate-800'
          }`}>
            {message.content}
            {travelMemoryEnabled && managementCard && <TravelPreferencesManagementCard card={managementCard} revision={revision} disabled={sending}
              onAction={(action, rev) => answerPreference({ travel_preference_action: action }, rev)} onAnswer={(answer, rev) => answerPreference({ travel_preference_answer: answer }, rev)} />}
            {travelMemoryEnabled && suggestionCard && <TripPreferenceSuggestionCard card={suggestionCard} revision={revision} disabled={sending}
              onAnswer={(answer, rev) => answerPreference({ trip_preference_suggestion_answer: answer }, rev)} />}
            {travelMemoryEnabled && nextTripCard && <NextTripOfferCard card={nextTripCard} revision={revision} disabled={sending}
              onAnswer={(answer, rev) => answerPreference({ next_trip_answer: answer }, rev)} />}
            {favoriteCard && <FavoriteConfirmationCard card={favoriteCard}
              disabled={sending} onAnswer={answerFavorite} />}
          </div>
        )
      })}
    </div>
  )
})

export function TripDetailRedesign({ trip: record, tripId, userId, workspace }: Props) {
  const navigate = useNavigate()
  const trip = useMemo(() => toTrip({ ...record, trip_id: tripId }), [record, tripId])
  const canManage = record.user_id === userId
  const updateTrip = useUpdateTrip()
  const { sidebar, separator, resizing } = useTripResize()
  const [editing, setEditing] = useState<TripField | null>(null)
  const [openChatMenu, setOpenChatMenu] = useState<string | null>(null)
  const { chats, setMainChat, selected, chatId, messages, pending, draft, setDraft, openChat, submit, answerFavorite, answerPreference, retryPreference, revision, canSubmit, change, sending, loading, error } =
    useTripConversations(tripId, userId, canManage)
  const back = () => {
    if (chatId) openChat()
    else navigate('/trips')
    setOpenChatMenu(null)
  }
  const days = record.start_date && record.end_date
    ? 1 + (Date.parse(record.end_date) - Date.parse(record.start_date)) / 86400000 : undefined
  // Trip creation also stores flexible dates and budget ranges as notes.
  // Keep confirmed dates and numeric budgets separate from these preferences.
  const notes = workspace.notes ?? []
  const flexible = notes.findLast((note) => /^\d+ days, /.test(note.text))?.text
  const range = notes.findLast((note) => note.text.startsWith('Budget: '))?.text.slice(8)
  const client = useQueryClient()
  const preference = useMutation({
    mutationFn: (text: string) => workspaceRequest<Workspace>('/trips/' + tripId + '/workspace', {
      method: 'PATCH', body: JSON.stringify({
        expected_revision: workspace.revision, notes: [...notes, { id: crypto.randomUUID(), text }],
      }),
    }),
    onSuccess: (result) => {
      client.setQueryData(['trip-workspace', tripId, userId], result)
      setEditing(null)
    },
    onError: () => { void client.invalidateQueries({ queryKey: ['trip-workspace', tripId, userId] }) },
  })
  const count = trip.travelers.length
  const summary = [
    ['Where', trip.destination.split(',')[0]],
    ['When', days ? days + (days === 1 ? ' day' : ' days') : trip.when || flexible || ''],
    ['Who', count ? count + (count === 1 ? ' traveler' : ' travelers') : ''],
    ['Budget', trip.budget || range || ''],
  ] as const
  const plannedDays = new Set(workspace.activities.map((item) => item.day)).size
  const total = workspace.activities.length
  const insight = total
    ? `${total} ${total === 1 ? 'activity' : 'activities'} · ${plannedDays} ${plannedDays === 1 ? 'day' : 'days'} planned`
    : 'No activities planned yet.'

  const handleRenameChat = (id: string) => {
    setOpenChatMenu(null)
    const title = window.prompt('Rename chat', chats.find((item) => item.id === id)?.name)?.trim()
    if (title) change.mutate({ id, title })
  }
  const handleSetMainChat = (id: string) => {
    setOpenChatMenu(null)
    void setMainChat(id)
  }
  const handleDeleteChat = (id: string) => {
    setOpenChatMenu(null)
    if (window.confirm('Delete this conversation and all of its messages?')) change.mutate({ id })
  }

  return (
    <div
      className={`trip-layout flex h-screen min-h-0 flex-col overflow-hidden lg:flex-row ${resizing ? 'cursor-col-resize select-none' : ''}`}
    >

      {/* =========================================================
          LEFT SIDEBAR
      ========================================================== */}

      <section
        {...sidebar}
        className="
          trip-sidebar
          flex
          min-h-0
          w-full
          shrink-0
          flex-col
          overflow-hidden
          border-b
          border-slate-200/90
          bg-white
          lg:w-[var(--trip-sidebar-width)]
          lg:border-b-0
        "
        id="trip-sidebar"
        aria-label="Trip details and chats"
      >
        <div className="flex min-h-0 flex-1 flex-col space-y-5 p-5 sm:p-6">

          {/* =====================================================
              HEADER
          ====================================================== */}

          <div className="flex items-center gap-3.5">
            <button
              type="button"
              onClick={back}
              disabled={sending}
              aria-label="Go back"
              className="
                grid
                h-9
                w-9
                shrink-0
                place-items-center
                rounded-full
                border
                border-slate-200
                text-slate-500
                transition
                hover:bg-slate-50
                hover:text-slate-900
              "
            >
              <ArrowLeft className="h-4 w-4" />
            </button>

            <div className="min-w-0">
              <h1
                className="
                  truncate
                  text-xl
                  font-bold
                  tracking-tight
                  text-slate-900
                "
              >
                {trip.name}
              </h1>

              <p className="text-xs font-medium text-slate-500">
                {trip.destination}
              </p>
            </div>
          </div>

          {/* =====================================================
              TRIP SUMMARY
          ====================================================== */}

          <div
            className="
              grid
              grid-cols-4
              items-center
              divide-x
              divide-slate-200/80
              rounded-full
              border
              border-slate-200
              bg-slate-50/80
              px-2
              py-2
              text-center
              shadow-sm
            "
          >
            {summary.map(
              ([label, value]) => (
                <button
                  type="button"
                  key={label}
                  disabled={!canManage}
                  onClick={() =>
                    setEditing(label)
                  }
                  aria-label={`${label}: ${value || "Not set"}`}
                  title={`${label}: ${label === "When" ? trip.when : value}`}
                  className="
                    min-w-0
                    truncate
                    px-1
                    text-[11px]
                    font-semibold
                    text-slate-700
                    hover:text-slate-950
                  "
                >
                  {value || label}
                </button>
              ),
            )}
          </div>

          {/* =====================================================
              ALL CHATS VIEW
          ====================================================== */}

          {(updateTrip.isError || preference.isError) && <p role="alert">Could not update this trip.</p>}
          {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
          {retryPreference && <button type="button" disabled={sending} onClick={() => void retryPreference()} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">Thử lại thao tác</button>}
          {canManage && loading && <p role="status" className="text-xs text-slate-500">Loading chats…</p>}
          {sending && <p role="status" className="text-xs text-slate-500">Sending…</p>}
          {!chatId ? (
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto">
              {/* =================================================
                  TRIP INSIGHT
              ================================================== */}

              <div
                className="
                  rounded-2xl
                  border
                  border-amber-200/80
                  bg-gradient-to-br
                  from-amber-50
                  via-amber-50/70
                  to-orange-50/50
                  p-4
                  shadow-sm
                "
              >
                <span
                  className="
                    mb-2
                    inline-flex
                    items-center
                    gap-1.5
                    rounded-full
                    bg-amber-100
                    px-2.5
                    py-1
                    text-[10px]
                    font-bold
                    uppercase
                    tracking-wider
                    text-amber-800
                  "
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  Trip insight
                </span>

                <p className="text-[13px] leading-relaxed text-slate-700">
                  {insight}
                </p>
              </div>

              {/* =================================================
                  ASK ANYTHING INPUT
              ================================================== */}

              {canManage && <form
                onSubmit={submit}
                className="
                  flex
                  w-full
                  items-center
                  gap-3
                  rounded-2xl
                  border
                  border-slate-300
                  bg-white
                  px-4
                  py-3
                  shadow-sm
                  transition-all
                  focus-within:border-slate-500
                  focus-within:shadow-md
                "
              >
                <input
                  value={draft ?? ''}
                  maxLength={10000}
                  onChange={(event) =>
                    setDraft(event.target.value)
                  }
                  placeholder="Ask anything else..."
                  className="
                    min-w-0
                    flex-1
                    border-0
                    bg-transparent
                    p-0
                    text-sm
                    font-medium
                    text-slate-800
                    placeholder:text-slate-400
                    outline-none
                    focus:border-0
                    focus:outline-none
                    focus:ring-0
                  "
                />

                <button
                  type="submit"
                  aria-label="Send"
                  disabled={!canSubmit}
                  className="
                    flex
                    h-9
                    w-9
                    shrink-0
                    items-center
                    justify-center
                    rounded-full
                    text-slate-400
                    transition
                    hover:bg-slate-100
                    hover:text-slate-800
                  "
                >
                  <Send className="h-4 w-4" />
                </button>
              </form>}

              {/* =================================================
                  SENT MESSAGES
              ================================================== */}

              {/* =================================================
                  TRIP CHATS
              ================================================== */}

              {canManage && <div className="space-y-3 pt-1">
                <div className="flex items-center justify-between">
                  <h2
                    className="
                      text-[11px]
                      font-bold
                      uppercase
                      tracking-wider
                      text-slate-400
                    "
                  >
                    Trip chats
                  </h2>
                </div>

                {!loading && !chats.length && <p className="text-sm text-slate-500">No chats for this trip yet.</p>}
                {chats.map((chat) => (
                  <div
                    key={chat.id}
                    className="relative"
                  >
                    {/* Chat item */}

                    <button
                      type="button"
                      disabled={sending}
                      aria-label={chat.name}
                      onClick={() => {
                        openChat(chat.id)
                        setOpenChatMenu(null)
                      }}
                      className={`
                        group
                        flex
                        w-full
                        items-center
                        justify-between
                        rounded-xl
                        border
                        p-3
                        text-left
                        transition
                        ${chat.main
                          ? 'border-slate-200/90 bg-slate-50/70'
                          : 'border-transparent hover:border-slate-200/70 hover:bg-slate-50/80'
                        }
                      `}
                    >
                      <span className="min-w-0 space-y-1 pr-2">
                        <span className="flex items-center gap-2">
                          <span
                            className="
                              truncate
                              text-xs
                              font-semibold
                              text-slate-900
                            "
                          >
                            {chat.name}
                          </span>

                          {chat.main && (
                            <span
                              className="
                                rounded-full
                                bg-slate-900
                                px-1.5
                                py-0.5
                                text-[9px]
                                font-bold
                                text-white
                              "
                            >
                              Main
                            </span>
                          )}
                        </span>

                        <span
                          className="
                            block
                            text-[11px]
                            font-medium
                            text-slate-400
                          "
                        >
                          {chat.updated}
                        </span>
                      </span>
                    </button>

                    {/* =================================================
                        MORE BUTTON
                    ================================================== */}

                    <button
                      type="button"
                      aria-label={`Chat options for ${chat.name}`}
                      onClick={(event) => {
                        event.stopPropagation()

                        setOpenChatMenu(
                          (current) =>
                            current === chat.id
                              ? null
                              : chat.id,
                        )
                      }}
                      className="
                        absolute
                        right-2
                        top-1/2
                        z-20
                        flex
                        h-8
                        w-8
                        -translate-y-1/2
                        items-center
                        justify-center
                        rounded-lg
                        text-slate-400
                        transition
                        hover:bg-slate-200/80
                        hover:text-slate-800
                      "
                    >
                      <MoreHorizontal className="h-4 w-4" />
                    </button>

                    {/* =================================================
                        CHAT OPTIONS DROPDOWN
                    ================================================== */}

                    {openChatMenu === chat.id && (
                      <div
                        className="
                          absolute
                          right-2
                          top-full
                          z-50
                          mt-1.5
                          w-52
                          overflow-hidden
                          rounded-xl
                          border
                          border-slate-200
                          bg-white
                          p-1.5
                          shadow-xl
                          ring-1
                          ring-black/5
                        "
                        onClick={(event) =>
                          event.stopPropagation()
                        }
                      >
                        {/* Rename */}

                        <button
                          type="button"
                          onClick={() =>
                            handleRenameChat(
                              chat.id,
                            )
                          }
                          className="
                            flex
                            w-full
                            items-center
                            gap-3
                            rounded-lg
                            px-3
                            py-2.5
                            text-left
                            text-sm
                            font-medium
                            text-slate-700
                            transition
                            hover:bg-slate-100
                          "
                        >
                          <Pencil className="h-4 w-4 text-slate-500" />

                          <span>
                            Rename chat
                          </span>
                        </button>

                        {/* Set as main */}

                        {!chat.main && (
                          <button
                            type="button"
                            onClick={() =>
                              handleSetMainChat(
                                chat.id,
                              )
                            }
                            className="
                              flex
                              w-full
                              items-center
                              gap-3
                              rounded-lg
                              px-3
                              py-2.5
                              text-left
                              text-sm
                              font-medium
                              text-slate-700
                              transition
                              hover:bg-slate-100
                            "
                          >
                            <Star className="h-4 w-4 text-slate-500" />

                            <span>
                              Set as main chat
                            </span>
                          </button>
                        )}

                        {/* Delete */}

                        <button
                          type="button"
                          onClick={() =>
                            handleDeleteChat(
                              chat.id,
                            )
                          }
                          className="
                            flex
                            w-full
                            items-center
                            gap-3
                            rounded-lg
                            px-3
                            py-2.5
                            text-left
                            text-sm
                            font-medium
                            text-red-600
                            transition
                            hover:bg-red-50
                          "
                        >
                          <Trash2 className="h-4 w-4" />

                          <span>
                            Delete chat
                          </span>
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>}
            </div>
          ) : (
            /* =====================================================
               SELECTED CHAT VIEW
            ====================================================== */

            <div className="flex min-h-0 flex-1 flex-col">

              {/* Chat header */}

              <div className="mb-3 flex items-center justify-between">
                <h2
                  className="
                    text-[11px]
                    font-bold
                    uppercase
                    tracking-wider
                    text-slate-400
                  "
                >
                  {selected?.name ??
                    'Trip chat'}
                </h2>

                <button
                  type="button"
                  disabled={sending}
                  onClick={back}
                  className="
                    text-xs
                    font-medium
                    text-slate-500
                    hover:text-slate-900
                  "
                >
                  All chats
                </button>
              </div>

              {/* Messages */}

              <TripChatMessages chatId={chatId} messages={messages} pending={pending} sending={sending} answerFavorite={answerFavorite} answerPreference={answerPreference} revision={revision} />

              {/* Chat input */}

              <form
                onSubmit={submit}
                className="
                  sticky
                  bottom-0
                  mt-3
                  flex
                  w-full
                  items-center
                  gap-2
                  rounded-2xl
                  border
                  border-slate-200
                  bg-white
                  px-3
                  py-2.5
                  pb-[max(0.625rem,env(safe-area-inset-bottom))]
                  shadow-sm
                  transition-all
                  focus-within:border-slate-400
                  focus-within:shadow-md
                "
              >
                <input
                  value={draft ?? ''}
                  maxLength={10000}
                  autoFocus={sending}
                  onChange={(event) =>
                    setDraft(event.target.value)
                  }
                  placeholder="Ask anything else..."
                  className="
                    min-w-0
                    flex-1
                    border-0
                    bg-transparent
                    p-0
                    text-sm
                    text-slate-800
                    placeholder:text-slate-400
                    outline-none
                    focus:border-0
                    focus:outline-none
                    focus:ring-0
                  "
                />

                <button
                  type="submit"
                  aria-label="Send"
                  disabled={!canSubmit}
                  className="
                    flex
                    h-8
                    w-8
                    shrink-0
                    items-center
                    justify-center
                    rounded-full
                    text-slate-400
                    transition
                    hover:bg-slate-100
                    hover:text-slate-800
                  "
                >
                  <Send className="h-4 w-4" />
                </button>
              </form>
            </div>
          )}
        </div>
      </section>

      <div
        role="separator"
        tabIndex={0}
        aria-label="Resize trip details"
        aria-orientation="vertical"
        aria-controls="trip-sidebar"
        {...separator}
        className={`group z-10 hidden w-2.5 shrink-0 touch-none cursor-col-resize items-center justify-center border-x border-slate-200 bg-slate-50 outline-none hover:bg-slate-200 focus-visible:bg-slate-200 lg:flex ${resizing ? 'bg-slate-200' : ''}`}
      >
        <span aria-hidden="true" className="h-10 w-0.5 rounded-full bg-slate-400 group-hover:bg-slate-600 group-focus-visible:bg-slate-600" />
      </div>

      {/* =========================================================
          TRIP FIELD MODALS
      ========================================================== */}

      <TripFieldModals
        field={editing}
        destination={trip.destination}
        when={trip.when || flexible || ''}
        currency={record.currency ?? 'VND'}
        budget={record.budget == null ? range ?? '' : String(record.budget)}
        travelerCount={
          trip.travelers.length
        }
        onClose={() =>
          setEditing(null)
        }
        onSave={(changes) => {
          if (updateTrip.isPending || preference.isPending) return
          if (changes.when && /^\d+ days, /.test(changes.when)) {
            preference.mutate(changes.when)
            return
          }
          if (changes.budget && !/^\d+$/.test(changes.budget)) {
            if (changes.budget === 'Any budget' && record.budget != null) changes.budget = ''
            else {
              preference.mutate('Budget: ' + changes.budget)
              return
            }
          }
          const { travelers, ...fields } = changes
          updateTrip.mutate({
            id: tripId,
            changes: {
              ...fields,
              ...(travelers === undefined ? {} : {
                travelers: Array.from({ length: travelers }, (_, i) => trip.travelers[i] ?? 'T' + (i + 1)),
              }),
            },
          }, { onSuccess: () => setEditing(null) })
        }}
      />
      <TripWorkspacePanel trip={trip} generated={record.saved} duration={days} canManage={canManage}/>
    </div>
  )
}
