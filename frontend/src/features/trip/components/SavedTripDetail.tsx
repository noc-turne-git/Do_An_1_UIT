import { useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, Send, Sparkles, MessageCircle } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useConversations } from '../../chat/services/useConversations'
import { ConversationActions } from '../../chat/components/ConversationActions'
import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import { getTripWorkspaceView } from '../services/savedTripView'
import { TripWorkspace } from './TripWorkspace'

export function SavedTripDetail({ tripId, title, saved, conversationId }: {
  tripId: string
  title: string | null
  saved: SavedItinerary | null
  conversationId?: string | null
}) {
  const { data: conversations } = useConversations()
  const navigate = useNavigate()
  const [prompt, setPrompt] = useState('')
  const layoutRef = useRef<HTMLDivElement>(null)
  const [sidebarWidth, setSidebarWidth] = useState(33.33)
  const [resizing, setResizing] = useState(false)
  const days = saved?.itinerary.days ?? []
  const travelerCount = saved?.details?.travelers
  const trip = getTripWorkspaceView(tripId, title, saved)
  const chat = conversations?.find((item) => item.conversation_id === conversationId)
  const chatTitle = chat?.title ?? 'Trip planning'
  const chatPath = conversationId ? `/chats?conversation_id=${conversationId}` : undefined
  const count = days.reduce((sum, day) => sum + day.activities.length, 0)
  const resize = (width: number) => setSidebarWidth(Math.min(55, Math.max(28, width)))
  const summary = [
    trip.destination.split(',')[0], trip.duration || 'Dates pending',
    travelerCount != null ? `${travelerCount} travelers` : 'Travelers',
    trip.budget || 'Budget not set',
  ]

  return (
    <div ref={layoutRef} style={{ '--trip-sidebar-width': `${sidebarWidth}%` } as CSSProperties}
      className={`flex min-h-screen min-w-0 flex-col bg-white lg:h-dvh lg:min-h-0 lg:flex-row lg:overflow-hidden ${resizing ? 'cursor-col-resize select-none' : ''}`}>
      <aside id="saved-trip-sidebar" aria-label="Trip details and chats"
        className="flex min-h-0 w-full shrink-0 flex-col border-b border-slate-200 bg-white lg:w-[var(--trip-sidebar-width)] lg:border-b-0">
        <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto p-5 sm:p-6">
          <header className="flex items-center gap-3.5">
            <Link to="/trips" aria-label="Back to trips" className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-slate-200 text-slate-500 hover:bg-slate-50">
              <ArrowLeft size={17} />
            </Link>
            <div className="min-w-0">
              <h1 className="truncate text-xl font-bold tracking-tight text-slate-900">{trip.name}</h1>
              <p className="text-xs font-medium text-slate-500">{trip.destination}</p>
            </div>
          </header>
          <div className="grid grid-cols-4 divide-x divide-slate-200 rounded-full border border-slate-200 bg-slate-50 px-2 py-3 text-center text-xs text-slate-700 shadow-sm">
            {summary.map((value, index) => <span key={index} title={value} className="min-w-0 truncate px-1.5">{value}</span>)}
          </div>
          {saved && <section className="rounded-2xl border border-amber-200 bg-amber-50/70 p-4 shadow-sm">
            <h2 className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-amber-100 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider text-amber-800">
              <Sparkles size={13} /> Trip insight
            </h2>
            <p className="text-sm leading-relaxed text-slate-700">{count} activities scheduled across {days.length} days. {chatPath ? 'Continue planning to request a change to your saved itinerary.' : 'Your itinerary is saved.'}</p>
          </section>}
          {chatPath && <form onSubmit={(event) => {
            event.preventDefault()
            if (prompt.trim()) navigate(chatPath, { state: { draftPrompt: prompt.trim() } })
          }} className="flex items-center gap-3 rounded-2xl border border-slate-300 bg-white px-4 py-3 shadow-sm">
            <input aria-label="Ask about this trip" value={prompt} onChange={(event) => setPrompt(event.target.value)}
              placeholder="Ask anything else..." className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-slate-400" />
            <button title="Continue in chat" aria-label="Continue in chat" type="submit" disabled={!prompt.trim()}
              className="grid h-8 w-8 shrink-0 place-items-center rounded-full text-slate-500 hover:bg-slate-100 disabled:opacity-40"><Send size={17} /></button>
          </form>}
          <div className="space-y-3">
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-400">Trip chats</h2>
            {chatPath && conversationId ? (
              <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
                <Link to={chatPath} className="min-w-0 flex-1 text-left">
                  <div className="flex items-center gap-2">
                    <MessageCircle size={15} className="shrink-0 text-slate-500" />
                    <span className="truncate text-sm font-semibold text-slate-900">{chatTitle}</span>
                    <span className="rounded-full bg-slate-900 px-2 py-0.5 text-[10px] font-medium text-white">Main</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-500">Continue planning</p>
                </Link>
                <ConversationActions conversationId={conversationId} title={chatTitle} onDeleted={() => setPrompt('')} />
              </div>
            ) : <p className="text-sm text-slate-500">No linked chat.</p>}
          </div>
        </div>
      </aside>
      <div role="separator" aria-label="Resize trip sidebar" aria-orientation="vertical" aria-controls="saved-trip-sidebar"
        aria-valuemin={28} aria-valuemax={55} aria-valuenow={Math.round(sidebarWidth)} tabIndex={0}
        onPointerDown={(event) => {
          if (event.button !== 0) return
          event.currentTarget.setPointerCapture(event.pointerId)
          setResizing(true)
        }}
        onPointerMove={(event) => {
          if (!resizing || !layoutRef.current) return
          const rect = layoutRef.current.getBoundingClientRect()
          if (rect.width) resize((event.clientX - rect.left) / rect.width * 100)
        }}
        onPointerUp={() => setResizing(false)} onLostPointerCapture={() => setResizing(false)}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault()
            resize(sidebarWidth + (event.key === 'ArrowLeft' ? -2 : 2))
          }
        }} className="hidden w-2 shrink-0 cursor-col-resize items-center justify-center bg-white lg:flex">
        <span className="h-12 w-0.5 rounded-full bg-slate-300" />
      </div>
      <TripWorkspace trip={trip} savedTrip={{ itinerary: saved, conversationId }} />
    </div>
  )
}
