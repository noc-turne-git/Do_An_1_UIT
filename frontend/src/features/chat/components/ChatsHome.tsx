
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowUp,
  AudioWaveform,
  CalendarPlus,
  MapPin,
  Sparkles,
} from 'lucide-react'

import { useAuthStore } from '../../auth/store/useAuthStore'
import { chatApi, type ChatCheckpoint, type ChatMessage, type ChatPlanningProgress, type ChatPlanningStage, type ChatTripRequest, type ChatTurnContext, type PlanningAction, type PlanningAnswer, type FavoriteAnswer } from '../services/chatApi'
import { travelPreferenceCards } from '../services/travelPreferenceInteraction'
import { TravelPreferencesManagementCard } from './TravelPreferencesManagementCard'
import { TripPreferenceSuggestionCard, NextTripOfferCard } from './TripPreferenceCards'
import type { ManagementAction, ManagementAnswer, SuggestionAnswer, NextTripAnswer } from '../services/chatApi'
import { FavoriteConfirmationCard } from './FavoriteConfirmationCard'
import { favoriteCardsByMessage, favoriteLabels, refreshChatSavedPlaces } from '../services/favoriteInteraction'
import { buildTripPrompt } from '../../trip/services/tripPrompt'
import { getTripWorkspaceView } from '../../trip/services/savedTripView'
import { useSavedTrip } from '../../trip/hooks/useSavedTrip'
import { TripWorkspace } from '../../trip/components/TripWorkspace'
import {
  NewTripModal,
  type NewTripInput,
} from '../../trip/components/NewTripModal'
import { TripFieldModals } from '../../trip/components/TripFieldModals'
import { ChatItinerary } from './ChatItinerary'
import { ConversationActions } from './ConversationActions'
import { useConversations } from '../services/useConversations'
import { PlanningFactForm } from './PlanningFactForm'
import { asksForBasicGardenTicket } from '../services/planningFacts'
import { DiscoverPanel } from './DiscoverPanel'
import { ChatTripOverview, ChatDestinationChoices, ChatBudgetChart } from './ChatRichCards'
import { ChatRouteMapPanel } from './ChatRouteMapPanel'
import { ChatDestinationShowcase } from './ChatDestinationShowcase'
import { ChatSearchResults } from './ChatSearchResults'
import { completedItinerary, tripFacts, tripOverviewKey, tripOverviewLabels, tripOverviewUpdates } from '../services/tripFacts'
import { readSessionDraft, sessionDraftKey, useSessionDraft, writeSessionDraft } from '../../../hooks/useSessionDraft'

const roomQuestionText = 'Bạn dự định phân bao nhiêu khách trong từng phòng khi ở khách sạn'
const previousRoomQuestion = /^Bạn dự định phân số khách trong từng phòng(?: tại [^\n]+? thế nào để ước tính chi phí\?[^\n]*)?(?=\n|$)/
const previousGardenQuestion = /^Bạn có thể xác nhận (?:mức giá trong biểu phí, )?dịch vụ sẽ sử dụng tại ([^\n]+?) không\? Điều kiện công bố: Một lượt ngắm cảnh\/chụp ảnh cơ bản của người lớn, tách thuê đồ, đồ uống gọi thêm và xe đưa đón\.(?: Chỉ cộng một lần cho cùng vé và cùng khách\.)?(?=\n|$)/
const gardenQuestionText = 'Bạn muốn dùng vé tham quan cơ bản tại $1 chứ?\nVé dành cho người lớn, gồm ngắm cảnh và chụp ảnh. Thuê đồ, đồ uống và xe đưa đón tính riêng.'

type TripField = 'Where' | 'When' | 'Who' | 'Budget'

function tripHeaderValues(request?: ChatTripRequest | null) {
  if (!request) return { Where: '', When: '', Who: '', Budget: '' }

  const { destination, start, end, duration, adults, children, count, budget } = tripFacts(request)
  const days = duration ?? (start && end ? 1 + (Date.parse(end) - Date.parse(start)) / 86400000 : null)
  const scope = budget?.scope === 'per_person' ? ' / person'
    : budget?.scope === 'per_person_per_day' ? ' / person / day'
    : budget?.scope === 'group_per_day' ? ' / day' : ''

  return {
    Where: destination ?? '',
    When: days && days > 0 ? `${days} ${days === 1 ? 'day' : 'days'}` : '',
    Who: count !== null ? `${count} ${count === 1 ? 'person' : 'people'}`
      : adults !== null ? `${adults} ${adults === 1 ? 'adult' : 'adults'}`
      : children !== null ? `${children} ${children === 1 ? 'child' : 'children'}` : '',
    Budget: budget && budget.amount !== null
      ? `${budget.amount.toLocaleString('vi-VN')} ${budget.currency}${scope}` : '',
  }
}

const planningStatus: Record<string, string> = {
  blocked: 'Chưa có lịch trình cho yêu cầu hiện tại.',
  infeasible: 'Chưa có lịch trình phù hợp với các ràng buộc hiện tại.',
  timeout: 'Đã hết thời gian tìm lịch trình.',
  validation_failed: 'Lịch trình chưa đạt kiểm tra.',
  error: 'Không thể lập lịch trình cho yêu cầu hiện tại.',
  READY: 'Đã chuẩn bị dữ liệu lập lịch.',
  READY_WITH_WARNINGS: 'Đã chuẩn bị dữ liệu lập lịch. Một số thông tin còn cần kiểm tra.',
  INSUFFICIENT_DATA: 'Dữ liệu lập lịch còn thiếu.',
  USER_ACTION_REQUIRED: 'Còn ràng buộc cần bạn điều chỉnh.',
  WAITING_RECONCILIATION: 'Đang chờ kiểm tra kết quả tìm địa điểm.',
  BLOCKED_UPSTREAM: 'Chưa thể chuẩn bị dữ liệu lập lịch từ yêu cầu hiện tại.',
}

const stageLabels: Record<ChatPlanningStage, string> = {
  finding_places: 'Đang tìm địa điểm…',
  estimating_budget: 'Đang tính ngân sách…',
  building_itinerary: 'Đang lập lịch trình…',
  checking_itinerary: 'Đang kiểm tra lịch trình…',
}

export function ChatsHome() {
  const firstName = useAuthStore((state) => state.user?.firstName.trim() || state.user?.lastName.trim() || '')
  const [searchParams, setSearchParams] = useSearchParams()
  const conversationId = searchParams.get('conversation_id') ?? searchParams.get('chatTrip') ?? undefined
  const authUserId = useAuthStore((state) => state.user?.id ?? 'anonymous')
  const draftKey = sessionDraftKey(authUserId, 'chat', conversationId ?? 'new')
  const [prompt, setPrompt] = useSessionDraft(draftKey, '')
  const queryClient = useQueryClient()
  const [pendingMessage, setPendingMessage] = useState<ChatMessage | null>(null)
  const mounted = useRef(true)
  const splitRef = useRef<HTMLDivElement>(null)
  const [chatWidth, setChatWidth] = useState(50)
  const [resizing, setResizing] = useState(false)
  const promptInputRef = useRef<HTMLTextAreaElement>(null)
  const resizeChat = (width: number) => setChatWidth(Math.min(70, Math.max(30, width)))
  const [createTripOpen, setCreateTripOpen] = useSessionDraft(`${draftKey}:create-trip-open`, false)
  const [tripField, setTripField] = useSessionDraft<TripField | null>(`${draftKey}:field`, null)
  const [sending, setSending] = useState(false)
  const [planningProgress, setPlanningProgress] = useState<(ChatPlanningProgress & {
    authUserId: string; conversationId?: string
  }) | null>(null)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const [chatError, setChatError] = useState('')
  // Per conversation, the itinerary the route map was opened over. A newer itinerary closes the map.
  const [routeOpenedOver, setRouteOpenedOver] = useState<Record<string, string | null | undefined>>({})
  const [retryTurn, setRetryTurn] = useState<{ context: ChatTurnContext; signature: string; content: string } | null>(null)
  const [budgetAmount, setBudgetAmount] = useState('')
  const history = useQuery({
    queryKey: ['chat', 'messages', authUserId, conversationId],
    queryFn: () => chatApi.history(conversationId!),
    enabled: !!conversationId,
    retry: false,
  })
  const tripUpdates = useMemo(() => tripOverviewUpdates(history.data ?? []), [history.data])
  const conversations = useConversations()
  const linkedConversation = conversations.data?.find((chat) => chat.conversation_id === conversationId)
  const chatTitle = linkedConversation?.title
    ?? history.data?.find((message) => message.role === 'user')?.content.slice(0, 80) ?? 'New chat'
  const checkpoint = useQuery({
    queryKey: ['chat', 'checkpoint', authUserId, conversationId],
    queryFn: () => chatApi.checkpoint(conversationId!),
    enabled: !!conversationId,
    retry: false,
  })
  const activeProgress = sending && planningProgress?.authUserId === authUserId
    && planningProgress.conversationId === conversationId ? planningProgress : null
  const favoriteCards = favoriteCardsByMessage(history.data ?? [])
  const preferenceCards = travelPreferenceCards(history.data ?? [])
  const travelMemoryEnabled = useAuthStore(state => !Object.hasOwn(state.preferences ?? {}, 'longTermMemory') || state.preferences?.longTermMemory === true)
  const routeResult = [...(history.data ?? [])].reverse().find((message) => message.route_result?.status === 'COMPLETED')?.route_result
  const pendingTrip = activeProgress?.trip_request
  const pendingTripKey = tripOverviewKey(pendingTrip)
  const showTripPreview = pendingTrip && pendingTripKey !== tripOverviewKey(checkpoint.data?.trip_request)
    && tripOverviewLabels(pendingTrip).size > 0
  const headerValues = tripHeaderValues(pendingTrip ?? checkpoint.data?.trip_request)
  const showHistory = sending || Boolean(conversationId && (
    !history.isSuccess || history.data.length > 0 || checkpoint.data?.workflow_id
  ))
  const openQuestion = checkpoint.data?.questions.find((question) => question.status === 'open')
  const interaction = openQuestion?.interaction
  const asksRoomOccupancy = interaction?.issue === 'PRICE_FACTS' && interaction.fields.includes('room_occupancies')
  const asksGardenTicket = interaction && asksForBasicGardenTicket(interaction)
  const planningMessage = planningStatus[
    checkpoint.data?.planning_outcome ?? checkpoint.data?.readiness ?? checkpoint.data?.phase ?? ''
  ]
  const completedItineraryId = checkpoint.data?.planning_outcome === 'completed' && checkpoint.data.itinerary
    ? checkpoint.data.itinerary_id : null
  const savedItineraryId = checkpoint.data?.saved_itinerary_id
  // Failed, incomplete and information-only turns keep the last completed itinerary on screen.
  const latestItinerary = completedItinerary(checkpoint.data)
  const displayedItineraryId = latestItinerary?.itinerary_id ?? null
  const showRouteOverItinerary = Boolean(conversationId && routeResult
    && routeOpenedOver[conversationId] === displayedItineraryId)
  const itineraryActionMessageId = (history.data ?? []).find((message) =>
    message.role === 'assistant' && message.itinerary_id && message.itinerary_id === (displayedItineraryId ?? savedItineraryId))?.message_id
  const savedTripId = savedItineraryId && checkpoint.data?.trip_id
    ? checkpoint.data.trip_id
    : linkedConversation?.saved_itinerary_id ? linkedConversation.trip_id ?? undefined : undefined
  const savedTrip = useSavedTrip(savedTripId)
  const isDraftItinerary = Boolean(latestItinerary
    && latestItinerary.itinerary_id !== (savedItineraryId ?? linkedConversation?.saved_itinerary_id))
  const chatItinerary = latestItinerary && (isDraftItinerary || latestItinerary.itinerary_preview)
    ? { place_names: {}, ...latestItinerary.itinerary_preview, itinerary: latestItinerary.itinerary } : null
  const workspaceTripId = savedTripId ?? checkpoint.data?.trip_id ?? conversationId
  const savedItinerary = savedTrip.isFetching ? null : savedTrip.data?.saved
  const workspace = {
    itinerary: isDraftItinerary ? chatItinerary : savedItinerary ?? chatItinerary ?? savedTrip.data?.saved ?? null,
    conversationId,
    onPlanWithIdea: setPrompt,
  }
  const itineraryDestination = chatItinerary?.details?.destination ?? checkpoint.data?.trip_request?.destination.city
  const workspaceTitle = isDraftItinerary ? itineraryDestination ?? null
    : savedTrip.data?.title ?? linkedConversation?.trip_title ?? itineraryDestination ?? null
  const findingTrip = Boolean(conversationId && !savedTripId && (checkpoint.isPending || conversations.isLoading))
  const tripLookupFailed = Boolean(conversationId && !savedTripId && checkpoint.isError && !checkpoint.data)

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ block: 'end', behavior: 'smooth' })
  }, [sending, history.data, pendingMessage, activeProgress?.stage, pendingTripKey])

  useEffect(() => {
    const input = promptInputRef.current
    if (!input) return
    input.style.height = 'auto'
    input.style.height = `${Math.min(input.scrollHeight, 220)}px`
    input.style.overflowY = input.scrollHeight > 220 ? 'auto' : 'hidden'
  }, [prompt])

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const [tripDetails, setTripDetails] = useSessionDraft(`${draftKey}:trip-details`, {
    destination: '',
    when: '',
    budget: 'Any budget',
    travelers: 1,
    adults: 1,
    children: 0,
    infants: 0,
    pets: 0,
  })

  const navigate = useNavigate()

  const saveItinerary = useMutation({
    mutationFn: ({ id, itineraryId, revision }: { id: string; itineraryId: string; revision: number }) =>
      chatApi.saveTrip(id, itineraryId, revision),
    onSuccess: (result, variables) => {
      queryClient.setQueryData(['chat', 'checkpoint', authUserId, variables.id], result)
      void queryClient.invalidateQueries({ queryKey: ['chat', 'conversations'] })
      void queryClient.invalidateQueries({ queryKey: ['trips', 'saved', authUserId] })
      void queryClient.invalidateQueries({ queryKey: ['saved-trip', result.trip_id] })
      void queryClient.invalidateQueries({ queryKey: ['trip-workspace', result.trip_id] })
      void queryClient.invalidateQueries({ queryKey: ['trip-map', result.trip_id] })
    },
    onError: (error, variables) => {
      if ('status' in error && error.status === 409) {
        void queryClient.invalidateQueries({ queryKey: ['chat', 'checkpoint', authUserId, variables.id] })
      }
    },
  })

  const closeCreateTrip = () => {
    setCreateTripOpen(false)
    if (searchParams.has('newTrip')) {
      const next = new URLSearchParams(searchParams)
      next.delete('newTrip')
      setSearchParams(next, { replace: true })
    }
  }

  const sendingRef = useRef(false)
  const sendTurn = async (content: string, planningAnswer?: PlanningAnswer, destinationOptionId?: string,
    favoriteAnswer?: FavoriteAnswer, favoriteRevision?: number, preferenceAction?: ManagementAction, preferenceAnswer?: ManagementAnswer, preferenceRevision?: number, suggestionAnswer?: SuggestionAnswer, nextTripAnswer?: NextTripAnswer) => {
    if (!content || sendingRef.current || sending || saveItinerary.isPending || history.isFetching || checkpoint.isFetching) return
    if ((favoriteAnswer || preferenceAction || preferenceAnswer || suggestionAnswer || nextTripAnswer) && useAuthStore.getState().user?.id !== authUserId) return
    const preferenceCardInput = Boolean(preferenceAction || preferenceAnswer)
    const signature = JSON.stringify([authUserId, conversationId, content, planningAnswer, destinationOptionId, favoriteAnswer, favoriteRevision, preferenceAction, preferenceAnswer, preferenceRevision, suggestionAnswer, nextTripAnswer])
    const retryContext = retryTurn?.signature === signature ? retryTurn.context : null
    const active = checkpoint.data
    const context = retryContext ?? (preferenceAction || preferenceAnswer || suggestionAnswer || nextTripAnswer ? {
      input_id: crypto.randomUUID(), travel_preference_action: preferenceAction, travel_preference_answer: preferenceAnswer, trip_preference_suggestion_answer: suggestionAnswer, next_trip_answer: nextTripAnswer, expected_revision: preferenceRevision,
    } : favoriteAnswer ? {
      input_id: crypto.randomUUID(), favorite_answer: favoriteAnswer, expected_revision: favoriteRevision,
    } : {
      input_id: crypto.randomUUID(),
      workflow_id: active?.workflow_id ?? undefined,
      episode_id: active?.episode_id ?? undefined,
      question_id: planningAnswer?.question_id ?? (interaction ? undefined : openQuestion?.question_id ?? undefined),
      expected_revision: active?.revision,
      expected_transitions: active?.transitions ?? undefined,
      expected_input_revision: active?.input_revision ?? undefined,
      planning_answer: planningAnswer,
      destination_option_id: destinationOptionId,
    })
    sendingRef.current = true
    if (!preferenceCardInput) {
      setPendingMessage({
        message_id: `pending-${crypto.randomUUID()}`,
        conversation_id: conversationId ?? '',
        role: 'user',
        content,
        created_at: new Date().toISOString(),
      })
      setPrompt('')
    }
    setPlanningProgress(null)
    setSending(true)
    setChatError('')
    try {
      const message = await chatApi.send(content, conversationId, context,
        (progress) => setPlanningProgress({ ...progress, authUserId, conversationId }))
      queryClient.setQueryData<ChatMessage[]>(
        ['chat', 'messages', authUserId, message.conversation_id],
        (current = []) => {
          const assistant = {
            ...message.assistant,
            ...(message.trip_request ? { trip_snapshot: message.trip_request } : {}),
          }
          const summary = message.trip_summary ? { ...message.trip_summary } : null
          if (summary && (assistant.itinerary_display == null || summary.content === assistant.itinerary_display)) {
            summary.itinerary_id = assistant.itinerary_id ?? message.itinerary_id
            summary.itinerary_budget = assistant.itinerary_budget
            assistant.itinerary_id = null
            assistant.itinerary_display = null
            assistant.itinerary_budget = null
          }
          const messages = new Map(current.map((item) => [item.message_id, item]))
          const turnMessages = [...(preferenceCardInput ? [] : [message]), assistant, ...(summary ? [summary] : [])]
          for (const item of turnMessages) {
            messages.set(item.message_id, { ...messages.get(item.message_id), ...item })
          }
          return [...messages.values()]
        },
      )
      setPendingMessage(null)
      setRetryTurn(null)
      refreshChatSavedPlaces(queryClient, authUserId, message)
      if (message.travel_preferences_changed && useAuthStore.getState().user?.id === authUserId) void useAuthStore.getState().refreshProfile()
      if (favoriteAnswer || preferenceAction || preferenceAnswer || suggestionAnswer || nextTripAnswer) void queryClient.invalidateQueries({ queryKey: ['chat', 'messages', authUserId, message.conversation_id] })
      queryClient.setQueryData<ChatCheckpoint>(['chat', 'checkpoint', authUserId, message.conversation_id],
        (current) => current && current.revision > message.revision ? current
          : { ...message, latest_itinerary: completedItinerary(message) ?? completedItinerary(current) })
      if (message.assistant.route_result?.status === 'COMPLETED') {
        const itineraryId = completedItinerary(active)?.itinerary_id ?? null
        setRouteOpenedOver((current) => ({ ...current, [message.conversation_id]: itineraryId }))
      }
      if (message.trip_request === null || (conversationId && !active)) {
        void queryClient.invalidateQueries({ queryKey: ['chat', 'checkpoint', authUserId, message.conversation_id] })
      }
      void queryClient.invalidateQueries({ queryKey: ['chat', 'conversations', authUserId] })
      setBudgetAmount('')
      if (!conversationId && mounted.current) {
        writeSessionDraft(sessionDraftKey(authUserId, 'chat', message.conversation_id), readSessionDraft(draftKey, ''))
        writeSessionDraft(draftKey, '')
        const next = new URLSearchParams(searchParams)
        next.delete('chatTrip')
        next.set('conversation_id', message.conversation_id)
        setSearchParams(next, { replace: true })
      }
    } catch (error) {
      setPendingMessage(null)
      const status = error instanceof Error && 'status' in error ? error.status : undefined
      const canRetry = typeof status !== 'number' || status >= 500 || (status === 409 && retryContext !== null)
      setRetryTurn(canRetry ? { context, signature, content } : null)
      if (!planningAnswer && !destinationOptionId && !favoriteAnswer && !preferenceAction && !preferenceAnswer && !suggestionAnswer && !nextTripAnswer) setPrompt((draft) => draft || content)
      setChatError(error instanceof DOMException && error.name === 'TimeoutError'
        ? 'Lượt lập lịch mất nhiều thời gian. Bạn có thể thử lại để lấy kết quả của lượt này.'
        : error instanceof Error ? error.message : 'Không thể gửi tin nhắn.')
      if (conversationId && authUserId !== 'anonymous') void checkpoint.refetch()
    } finally {
      sendingRef.current = false
      setPlanningProgress(null)
      setSending(false)
    }
  }

  const submitPrompt = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void sendTurn(prompt.trim())
  }

  const sendPlanningAnswer = (label: string, action: PlanningAction, optionId?: string) => {
    if (!interaction) return
    void sendTurn(label, {
      question_id: interaction.question_id,
      expected_input_revision: interaction.input_revision,
      option_id: optionId,
      action,
    })
  }

  const saveTrip = (input: NewTripInput) => {
    setCreateTripOpen(false)
    const nextPrompt = buildTripPrompt(input)
    writeSessionDraft(sessionDraftKey(authUserId, 'chat', 'new'), nextPrompt)
    if (!conversationId) setPrompt(nextPrompt)
    navigate('/chats')
  }

  const itineraryActions = !sending && conversationId && checkpoint.data && (displayedItineraryId || savedItineraryId) && (
    <section className="flex flex-wrap items-center gap-3 pl-11">
      {displayedItineraryId && savedItineraryId !== displayedItineraryId && (
        <button type="button" disabled={saveItinerary.isPending || checkpoint.isFetching || authUserId === 'anonymous'}
          onClick={() => saveItinerary.mutate({
            id: conversationId, itineraryId: displayedItineraryId, revision: checkpoint.data!.revision,
          })}
          className="inline-flex items-center gap-2 rounded-full bg-neutral-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
          <CalendarPlus size={16} aria-hidden="true" />
          {saveItinerary.isPending ? 'Saving…' : savedItineraryId ? 'Save updated itinerary' : 'Save as trip'}
        </button>
      )}
      {authUserId === 'anonymous' && <p className="text-sm text-neutral-500">Sign in to save your trip.</p>}
      {savedItineraryId && checkpoint.data.trip_id && (
        <Link to={`/trips/${checkpoint.data.trip_id}`} className="text-sm font-medium text-emerald-700 underline">
          {savedItineraryId === displayedItineraryId ? 'Saved · View trip' : 'View saved trip'}
        </Link>
      )}
      {saveItinerary.isError && <p role="alert" className="text-sm text-red-600">{saveItinerary.error.message}</p>}
    </section>
  )

  const routePanel = (onBack?: () => void) => routeResult && <ChatRouteMapPanel
    key={routeResult.options.map((option) => option.mode).join(',') + routeResult.stops.map((stop) => stop.place_id).join(',')}
    result={routeResult} onBack={onBack} />

  return (
    <div className="flex h-[100dvh] min-h-0 flex-col overflow-hidden bg-white">
      {/* Header */}
      <header className="relative flex h-[60px] flex-none items-center justify-between gap-4 border-b border-[#eee] px-6 max-[540px]:min-h-[60px] max-[540px]:px-4">
        {conversationId && <div className="min-w-0 max-w-[50%] min-[900px]:max-w-[30%]">
          <ConversationActions conversationId={conversationId} title={chatTitle} showTitle
            disabled={sending || saveItinerary.isPending} onDeleted={() => navigate('/chats', { replace: true })} />
        </div>}
        <div className="ml-auto flex items-center gap-3.5">
          <div className="absolute left-1/2 flex max-w-[40%] -translate-x-1/2 rounded-full border border-[#e7e7e7] p-1 max-[900px]:hidden">
            {(['Where', 'When', 'Who', 'Budget'] as const).map((label) => (
              <button
                key={label}
                type="button"
                onClick={() => setTripField(label)}
                title={headerValues[label] ? `${label}: ${headerValues[label]}` : label}
                className={`min-w-0 truncate border-0 border-r border-[#eee] bg-transparent px-[13px] py-[7px] text-sm last:border-r-0 ${headerValues[label] ? 'font-semibold text-[#171717]' : 'shrink-0 text-[#888]'}`}
              >
                {headerValues[label] || label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => setCreateTripOpen(true)}
            className="inline-flex items-center gap-2 rounded-full bg-[#050505] px-4 py-2.5 text-sm font-semibold text-white no-underline max-[540px]:px-3 max-[540px]:py-[9px] max-[540px]:text-xs"
          >
            <CalendarPlus size={17} />
            Create a trip
          </button>
        </div>
      </header>

      {/* Main */}
      <div ref={splitRef} style={{ '--chat-width': `${chatWidth}%` } as React.CSSProperties} className={`flex min-h-0 flex-1 overflow-hidden max-[900px]:flex-col ${chatItinerary || savedTripId ? 'max-[900px]:overflow-y-auto' : 'max-[900px]:overflow-visible'} ${resizing ? 'cursor-col-resize select-none' : ''}`}>
        {/* Chat area */}
        <section id="chat-panel" className="relative flex w-[var(--chat-width)] min-w-0 shrink-0 items-center justify-center bg-white max-[900px]:w-full max-[900px]:min-h-[min(650px,calc(100vh-60px))]">
          {showHistory ? (
            <div className="absolute inset-x-0 top-0 bottom-36 overflow-y-auto px-7 py-8 max-[540px]:px-4" aria-live="polite">
              {history.isLoading && <p>Đang tải tin nhắn...</p>}
              <div className="mx-auto flex w-full max-w-[800px] flex-col gap-7">
                {[...(history.data ?? []), ...(pendingMessage ? [pendingMessage] : [])].map((message) => {
                  const isUser = message.role === 'user'
                  const favoriteCard = favoriteCards.get(message.message_id)
                  const managementCard = preferenceCards.management.get(message.message_id)
                  const suggestionCard = preferenceCards.suggestions.get(message.message_id)
                  const nextTripCard = preferenceCards.nextTrip.get(message.message_id)
                  const isCurrentItinerary = Boolean(message.itinerary_id && message.itinerary_id === completedItineraryId)
                  const itineraryDisplay = message.itinerary_id
                    ? message.itinerary_display ?? (isCurrentItinerary ? checkpoint.data?.itinerary_display : undefined)
                    : undefined
                  const itineraryBudget = message.itinerary_id
                    ? message.itinerary_budget ?? (isCurrentItinerary ? checkpoint.data?.itinerary : undefined)
                    : undefined
                  const tripUpdate = tripUpdates.get(message.message_id)
                  const labels = tripUpdate ? tripOverviewLabels(tripUpdate) : undefined
                  return (
                    <Fragment key={message.message_id}>
                      {tripUpdate && Boolean(labels?.size) && (
                        <article aria-label="Cập nhật thông tin chuyến đi" className="ml-11 min-w-0">
                          <ChatTripOverview request={tripUpdate} />
                        </article>
                      )}
                      <article
                        aria-label={isUser ? 'Tin nhắn của bạn' : 'Phản hồi từ Travelio'}
                        className={`flex min-w-0 items-start gap-3 ${isUser ? 'justify-end' : 'chat-assistant-reply justify-start'}`}
                      >
                        {!isUser && (
                          <span aria-hidden="true" className="mt-1 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-[#e8e8e8] bg-white text-[#171717]">
                            <Sparkles size={16} strokeWidth={1.8} />
                          </span>
                        )}
                        <div className={isUser
                          ? 'max-w-[85%] rounded-[22px] rounded-br-md bg-[#f1f3f5] px-5 py-3 text-[#202124]'
                          : 'min-w-0 max-w-[calc(100%-44px)] flex-1 py-1 text-[#202124]'}>
                          {isUser ? (
                            <p className="m-0 whitespace-pre-wrap text-left text-[15px] leading-7 [overflow-wrap:anywhere]">
                              {message.content}
                            </p>
                          ) : (
                            <ChatItinerary
                              content={(message.destination_showcase?.content.introduction ?? message.content)
                                .replace(message.search_results?.text || '\u0000', message.search_results?.introduction ?? '')
                                .replace(previousRoomQuestion, roomQuestionText)
                                .replace(previousGardenQuestion, gardenQuestionText)}
                              itineraryDisplay={itineraryDisplay}
                              allowItineraryFromContent={Boolean(message.itinerary_id) || !message.trip_snapshot}
                              tripOverviewLabels={labels} />
                          )}
                          {!isUser && travelMemoryEnabled && suggestionCard && <TripPreferenceSuggestionCard card={suggestionCard}
                            revision={checkpoint.data?.revision} disabled={sending || history.isFetching || checkpoint.isFetching || authUserId === 'anonymous'}
                            onAnswer={(answer, revision) => void sendTurn(answer.decision, undefined, undefined, undefined, undefined, undefined, undefined, revision, answer)} />}
                          {!isUser && travelMemoryEnabled && nextTripCard && <NextTripOfferCard card={nextTripCard}
                            revision={checkpoint.data?.revision} disabled={sending || history.isFetching || checkpoint.isFetching || authUserId === 'anonymous'}
                            onAnswer={(answer, revision) => void sendTurn(answer.decision, undefined, undefined, undefined, undefined, undefined, undefined, revision, undefined, answer)} />}
                          {!isUser && travelMemoryEnabled && managementCard && <TravelPreferencesManagementCard key={managementCard.card_id} card={managementCard}
                            revision={checkpoint.data?.revision} disabled={sending || history.isFetching || checkpoint.isFetching || authUserId === 'anonymous'}
                            onAction={(action, revision) => void sendTurn('Travel preferences', undefined, undefined, undefined, undefined, action, undefined, revision)}
                            onAnswer={(answer, revision) => void sendTurn(answer.decision, undefined, undefined, undefined, undefined, undefined, answer, revision)} />}
                          {!isUser && favoriteCard && <FavoriteConfirmationCard card={favoriteCard}
                            revision={checkpoint.data?.revision} disabled={sending || authUserId === 'anonymous'}
                            onAnswer={(card, decision) => void sendTurn(
                              decision === 'cancel' ? 'Hủy thao tác' : favoriteLabels[card.action], undefined, undefined,
                              { confirmation_id: card.confirmation_id, decision }, card.revision)} />}
                        </div>
                      </article>
                      {!isUser && message.destination_showcase && <ChatDestinationShowcase showcase={message.destination_showcase}
                        question={openQuestion} disabled={sending || history.isFetching || checkpoint.isFetching || saveItinerary.isPending}
                        onSelect={(option) => void sendTurn(option.city, undefined, option.option_id)} />}
                      {!isUser && message.search_results && <ChatSearchResults results={message.search_results} />}
                      {!isUser && itineraryBudget && <ChatBudgetChart itinerary={itineraryBudget} />}
                      {!isUser && isCurrentItinerary && (
                        <p role="status" className="pl-11 text-sm text-[#555]">Lịch trình hiện tại đã được kiểm tra.</p>
                      )}
                      {message.message_id === itineraryActionMessageId && itineraryActions}
                    </Fragment>
                  )
                })}
                {!sending && openQuestion?.kind === 'destination_choice' && openQuestion.question_id
                  && !(history.data ?? []).some((message) => message.destination_showcase?.question_id === openQuestion.question_id) && (
                  <ChatDestinationChoices options={openQuestion.options}
                    disabled={history.isFetching || checkpoint.isFetching || saveItinerary.isPending}
                    onSelect={(option) => void sendTurn(option.city, undefined, option.option_id)} />
                )}
                {interaction && (
                  <section aria-label="Trả lời câu hỏi lập kế hoạch" className="flex flex-col gap-2 pl-11">
                    {(asksRoomOccupancy || asksGardenTicket) && <PlanningFactForm question={interaction} disabled={sending} submit={sendPlanningAnswer} />}
                    <div className="flex flex-wrap gap-2">
                      {interaction.options.filter((option) =>
                        (!asksRoomOccupancy || option.action.kind === 'unknown')
                        && (!asksGardenTicket || option.action.kind !== 'decline')).map((option) => (
                        <button key={option.option_id} type="button" disabled={sending}
                          className="rounded-full border border-[#ddd] px-3 py-1.5 text-sm"
                          onClick={() => sendPlanningAnswer(option.label, option.action, option.option_id)}>
                          {option.label}
                        </button>
                      ))}
                    </div>
                    {interaction.issue === 'BUDGET_CONFLICT' && interaction.fields.includes('budget.amount') && (
                      <form className="flex flex-wrap items-center gap-2" onSubmit={(event) => {
                        event.preventDefault()
                        if (!budgetAmount || !Number.isSafeInteger(Number(budgetAmount))) return
                        sendPlanningAnswer(`Đổi ngân sách thành ${budgetAmount} VND`, {
                          kind: 'confirm_request_patch',
                          changes: [{ field: 'budget.amount', previous: interaction.current_values['budget.amount'],
                            value: Number(budgetAmount) }],
                        })
                      }}>
                        <input type="number" min={0} step={1} required aria-label="Ngân sách mới (VND)"
                          placeholder="Ngân sách mới (VND)" value={budgetAmount}
                          onChange={(event) => setBudgetAmount(event.target.value)}
                          className="rounded-lg border border-[#ddd] px-3 py-1.5 text-sm" />
                        <button type="submit" disabled={sending} className="rounded-lg bg-black px-3 py-1.5 text-sm text-white">
                          Xác nhận ngân sách
                        </button>
                      </form>
                    )}
                    {!asksRoomOccupancy && !asksGardenTicket && <PlanningFactForm question={interaction} disabled={sending} submit={sendPlanningAnswer} />}
                  </section>
                )}
                {!sending && planningMessage && (
                  <p role="status" className="pl-11 text-sm text-[#555]">
                    {planningMessage}
                  </p>
                )}
                {!itineraryActionMessageId && itineraryActions}
                {showTripPreview && (
                  <article aria-label="Cập nhật thông tin chuyến đi" className="flex min-w-0 items-start gap-3">
                    <span aria-hidden="true" className="mt-1 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-[#e8e8e8] bg-white text-[#171717]">
                      <Sparkles size={16} strokeWidth={1.8} />
                    </span>
                    <div className="min-w-0 flex-1 space-y-3 py-1 text-[#202124]">
                      <p className="text-[15px] leading-7">Mình đã nhận thông tin chuyến đi.</p>
                      <ChatTripOverview request={pendingTrip} />
                    </div>
                  </article>
                )}
                {sending && (
                  <div role="status" className="flex items-center gap-3">
                    <span aria-hidden="true" className="grid h-8 w-8 shrink-0 place-items-center rounded-full border border-[#e8e8e8] bg-white text-[#171717]">
                      <Sparkles size={16} strokeWidth={1.8} />
                    </span>
                    <span className="text-sm text-[#555]">
                      {activeProgress ? stageLabels[activeProgress.stage] : 'Đang xử lý yêu cầu…'}
                    </span>
                  </div>
                )}
                <div ref={messagesEndRef} />
              </div>
            </div>
          ) : <div className="flex flex-col items-center justify-center px-7 pb-[90px] text-center">
            <div className="relative mb-[23px] grid h-[120px] w-[120px] place-items-center rounded-full bg-[#b8f2d8] text-[#111] max-[540px]:h-24 max-[540px]:w-24">
              <Sparkles
                size={34}
                strokeWidth={1.8}
              />

              <span className="absolute right-[31px] top-8 grid h-[22px] w-[22px] place-items-center rounded-full bg-[#f42d55] text-white">
                <MapPin
                  size={13}
                  fill="currentColor"
                />
              </span>
            </div>

            <h1 className="mb-[17px] text-[clamp(28px,2.6vw,36px)] font-semibold tracking-[-1px] text-[#111]">
              Where to today{firstName ? `, ${firstName}` : ''}?
            </h1>

            <p className="m-0 text-[15px]  leading-[1.45] text-[#222]">
              Hey there, I’m here to assist you in planning your experience.
              <br />
              Ask me anything travel related.
            </p>

            <button
              type="button"
              className="mt-[23px] mb-[23px] inline-flex items-center gap-[9px] rounded-full border-0 bg-[#f1f1f1] px-4 py-[11px] text-[15px] text-[#222]"
            >
              <AudioWaveform size={16} />
              Update my assistant
            </button>
          </div>}

          {/* Composer */}
          <div className="absolute bottom-2 left-6 right-6">
            {(chatError || history.error) && <p role="alert" className="mb-2 text-sm text-red-600">{chatError || history.error?.message}</p>}
            {retryTurn && (retryTurn.context.travel_preference_action || retryTurn.context.travel_preference_answer || retryTurn.context.trip_preference_suggestion_answer || retryTurn.context.next_trip_answer) && <button type="button" disabled={sending} className="mb-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm" onClick={() => void sendTurn(retryTurn.content, undefined, undefined, undefined, undefined,
              retryTurn.context.travel_preference_action, retryTurn.context.travel_preference_answer, retryTurn.context.expected_revision,
              retryTurn.context.trip_preference_suggestion_answer, retryTurn.context.next_trip_answer)}>Thử lại thao tác</button>}
            <form
              onSubmit={submitPrompt}
              className="flex items-end gap-2 rounded-[18px] border border-[#ddd] bg-white p-2 shadow-[0_2px_12px_#0000000a]"
            >
              <textarea
                ref={promptInputRef}
                aria-label="Ask anything else"
                placeholder="Ask anything else..."
                rows={2}
                maxLength={10000}
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                    event.preventDefault()
                    event.currentTarget.form?.requestSubmit()
                  }
                }}
                className="min-h-[38px] min-w-0 flex-1 resize-none overflow-hidden border-0 p-2.5 text-[15px] leading-6 outline-none"
              />

              <button
                type="submit"
                aria-label="Send message"
                disabled={sending || saveItinerary.isPending || !prompt.trim() || history.isFetching}
                className="grid h-[38px] w-[38px] flex-none place-items-center rounded-full border-0 bg-[#111] text-white"
              >
                <ArrowUp size={18} />
              </button>
            </form>

            <p className="my-2 text-center text-xs text-[#888]">
              ⓘ Travelio can make mistakes. Check important info.
            </p>
          </div>
        </section>

        <div
          role="separator"
          tabIndex={0}
          aria-label="Điều chỉnh độ rộng khung chat"
          aria-orientation="vertical"
          aria-controls="chat-panel"
          aria-valuemin={30}
          aria-valuemax={70}
          aria-valuenow={Math.round(chatWidth)}
          onPointerDown={(event) => {
            if (event.button !== 0) return
            event.preventDefault()
            event.currentTarget.focus()
            event.currentTarget.setPointerCapture(event.pointerId)
            setResizing(true)
          }}
          onPointerMove={(event) => {
            if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
            const bounds = splitRef.current?.getBoundingClientRect()
            if (bounds?.width) resizeChat(((event.clientX - bounds.left) / bounds.width) * 100)
          }}
          onPointerUp={(event) => {
            if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
            setResizing(false)
          }}
          onLostPointerCapture={() => setResizing(false)}
          onPointerCancel={() => setResizing(false)}
          onDoubleClick={() => resizeChat(50)}
          onKeyDown={(event) => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
            event.preventDefault()
            resizeChat(event.key === 'Home' ? 30 : event.key === 'End' ? 70 : chatWidth + (event.key === 'ArrowLeft' ? -2 : 2))
          }}
          className="group flex w-2 shrink-0 touch-none cursor-col-resize items-center justify-center bg-[#f8f8f8] outline-none hover:bg-slate-200 focus-visible:bg-slate-200 max-[900px]:hidden"
        >
          <span className="h-12 w-1 rounded-full bg-slate-300 group-hover:bg-slate-500 group-focus-visible:bg-slate-500" />
        </div>

        {workspaceTripId && (chatItinerary || savedTripId) ? (
          <div className="flex min-h-0 min-w-0 flex-1 max-[900px]:min-h-[650px]">
            {showRouteOverItinerary && routePanel(() =>
              setRouteOpenedOver((current) => ({ ...current, [conversationId!]: undefined })))}
            {/* Hidden, not unmounted, so the workspace keeps its open tab. */}
            <div hidden={showRouteOverItinerary} className="contents">
            {chatItinerary || savedTrip.data ? <TripWorkspace
              key={conversationId}
              trip={getTripWorkspaceView(workspaceTripId, workspaceTitle, workspace.itinerary)}
              draftTrip={isDraftItinerary ? workspace : undefined}
              savedTrip={isDraftItinerary ? undefined : workspace}
              draftSave={isDraftItinerary && conversationId && displayedItineraryId ? {
                onSave: () => saveItinerary.mutate({ id: conversationId, itineraryId: displayedItineraryId, revision: checkpoint.data!.revision }),
                label: savedItineraryId ? 'Save updated itinerary' : 'Save as trip',
                pending: saveItinerary.isPending,
                disabled: checkpoint.isFetching || authUserId === 'anonymous',
                error: saveItinerary.isError ? saveItinerary.error.message : null,
              } : undefined}
            /> :<div className="flex min-h-0 flex-1 flex-col gap-3 rounded-tl-[22px] border-l border-slate-200 bg-white p-6">
              <h2 className="text-xl font-semibold">{linkedConversation?.trip_title ?? 'Saved trip'}</h2>
              {savedTrip.isError ? <>
                <p role="alert" className="text-sm text-slate-600">Could not load the saved trip.</p>
                <button type="button" onClick={() => void savedTrip.refetch()} className="self-start rounded-full border border-slate-200 px-4 py-2 text-sm">Try again</button>
              </> : <p role="status" className="text-sm text-slate-500">Loading saved trip…</p>}
              <Link to={`/trips/${savedTripId}`} className="text-sm font-medium underline">Open trip</Link>
            </div>}
            </div>
          </div>
        ) : findingTrip || tripLookupFailed ? (
          <div className="min-w-0 flex-1 rounded-tl-[22px] border-l border-slate-200 bg-white p-6">
            {findingTrip ? <p role="status" className="text-sm text-slate-500">Loading trip information…</p> : <>
              <p role="alert" className="text-sm text-slate-600">Could not check the trip linked to this chat.</p>
              <button type="button" onClick={() => {
                void checkpoint.refetch()
                void conversations.refetch()
              }} className="mt-3 rounded-full border border-slate-200 px-4 py-2 text-sm">Try again</button>
            </>}
          </div>
        ) : routePanel() ?? <DiscoverPanel />}
      </div>

      {/* Create trip */}
      <NewTripModal
        open={createTripOpen || searchParams.get('newTrip') === '1'}
        onClose={closeCreateTrip}
        onCreate={saveTrip}
      />

      {/* Trip fields */}
      <TripFieldModals
        draftKey={`${draftKey}:fields`}
        field={tripField}
        destination={tripDetails.destination}
        when={tripDetails.when}
        budget={tripDetails.budget}
        travelerCount={tripDetails.travelers}
        travelerParty={{ adults: tripDetails.adults ?? tripDetails.travelers, children: tripDetails.children ?? 0, infants: tripDetails.infants ?? 0, pets: tripDetails.pets ?? 0 }}
        onClose={() => setTripField(null)}
        onSave={(changes) => {
          setTripDetails((current) => ({
            ...current,
            ...changes,
          }))
          setTripField(null)
        }}
      />
    </div>
  )
}
