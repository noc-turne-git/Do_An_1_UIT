import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { MessageCircle, Plus } from 'lucide-react'
import type { ConversationSummary } from '../../chat/services/chatApi'
import { workspaceRequest } from '../../itinerary/services/workspaceService'

const chatPath = (id: string) => '/chats?conversation_id=' + encodeURIComponent(id)

export function TripConversations({ tripId, userId }: { tripId: string; userId: string }) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const chats = useQuery({
    queryKey: ['chat', 'conversations', userId, tripId],
    queryFn: ({ signal }) => workspaceRequest<ConversationSummary[]>('/chat/conversations?trip_id=' + tripId, { signal }),
  })
  const create = useMutation({
    mutationFn: () => workspaceRequest<{ conversation_id: string }>('/chat/conversations', {
      method: 'POST', body: JSON.stringify({ trip_id: tripId }),
    }),
    onSuccess: ({ conversation_id }) => {
      void client.invalidateQueries({ queryKey: ['chat', 'conversations', userId] })
      navigate(chatPath(conversation_id))
    },
  })
  return <section className="space-y-3">
    <div className="flex items-center justify-between gap-3">
      <h2 className="font-semibold">Trip chats</h2>
      <button disabled={create.isPending} onClick={() => create.mutate()} className="flex items-center gap-1 rounded-full bg-slate-900 px-3 py-2 text-xs font-medium text-white">
        <Plus size={14}/>New chat
      </button>
    </div>
    {create.isError && <p role="alert">Could not create chat. Please try again.</p>}
    {chats.isPending && <p role="status">Loading chats…</p>}
    {chats.isError && <p role="alert">Could not load chats. <button onClick={() => void chats.refetch()}>Retry</button></p>}
    {chats.data?.length === 0 && <p className="text-sm text-slate-500">No chats for this trip yet.</p>}
    {chats.data?.map((chat) => <Link key={chat.conversation_id} to={chatPath(chat.conversation_id)}
      className="flex items-center gap-3 rounded-xl border border-slate-200 p-3 text-sm hover:bg-slate-50">
      <MessageCircle size={17} className="shrink-0 text-slate-500"/><span className="truncate">{chat.title || 'Untitled chat'}</span>
    </Link>)}
  </section>
}
