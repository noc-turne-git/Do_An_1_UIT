import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { MoreHorizontal, Pencil, Trash2 } from 'lucide-react'
import { Modal } from '../../../components/Modal'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { chatApi, type ConversationListItem } from '../services/chatApi'
import { conversationKeys } from '../services/useConversations'

export function ConversationActions({ conversationId, title, showTitle = false, disabled = false, onDeleted }: {
  conversationId: string
  title: string
  showTitle?: boolean
  disabled?: boolean
  onDeleted: () => void
}) {
  const userId = useAuthStore((state) => state.user?.id ?? 'anonymous')
  const client = useQueryClient()
  const [menuOpen, setMenuOpen] = useState(false)
  const [dialog, setDialog] = useState<'rename' | 'delete' | null>(null)
  const [name, setName] = useState('')
  const key = conversationKeys(userId)
  const rename = useMutation({
    mutationFn: (value: string) => chatApi.rename(conversationId, value),
    onSuccess: (chat) => {
      client.setQueryData<ConversationListItem[]>(key, (items) =>
        items?.map((item) => item.conversation_id === chat.conversation_id ? { ...item, title: chat.title } : item))
      void client.invalidateQueries({ queryKey: key })
      setDialog(null)
    },
  })
  const remove = useMutation({
    mutationFn: () => chatApi.delete(conversationId),
    onSuccess: () => {
      client.setQueryData<ConversationListItem[]>(key, (items) =>
        items?.filter((item) => item.conversation_id !== conversationId))
      client.removeQueries({ queryKey: ['chat', 'messages', userId, conversationId] })
      client.removeQueries({ queryKey: ['chat', 'checkpoint', userId, conversationId] })
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['saved-trip'] })
      void client.invalidateQueries({ queryKey: ['trips', 'saved', userId] })
      setDialog(null)
      onDeleted()
    },
  })
  const pending = rename.isPending || remove.isPending
  const error = dialog === 'rename' ? rename.error : remove.error
  const open = (action: 'rename' | 'delete') => {
    setMenuOpen(false)
    rename.reset()
    remove.reset()
    setName(title)
    setDialog(action)
  }
  const close = () => { if (!pending) setDialog(null) }

  return (
    <div className="relative flex min-w-0 shrink items-center gap-1">
      {showTitle && (
        <button type="button" onClick={() => open('rename')} title="Rename chat" aria-label="Rename chat"
          disabled={disabled} className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-left font-semibold hover:bg-neutral-100 disabled:opacity-60">
          <span className="truncate">{title}</span><Pencil size={15} className="shrink-0 text-neutral-500" aria-hidden="true" />
        </button>
      )}
      <button type="button" aria-label={`Chat options for ${title}`} aria-expanded={menuOpen}
        disabled={disabled} onClick={() => setMenuOpen((current) => !current)}
        className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-neutral-500 hover:bg-neutral-200 disabled:opacity-50">
        <MoreHorizontal size={19} aria-hidden="true" />
      </button>
      {menuOpen && (
        <>
          <button aria-label="Close chat options" className="fixed inset-0 z-10 cursor-default" onClick={() => setMenuOpen(false)} />
          <div className="absolute right-0 top-full z-20 w-36 rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
            <button type="button" onClick={() => open('rename')} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm hover:bg-neutral-100">
              <Pencil size={15} /> Rename
            </button>
            <button type="button" onClick={() => open('delete')} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-red-600 hover:bg-red-50">
              <Trash2 size={15} /> Delete
            </button>
          </div>
        </>
      )}
      <Modal open={dialog !== null} onClose={close} className="!max-w-sm">
        <form role="dialog" aria-modal="true" aria-label={dialog === 'rename' ? 'Rename chat' : 'Delete chat'}
          onSubmit={(event) => {
            event.preventDefault()
            if (pending) return
            if (dialog === 'rename' && name.trim()) rename.mutate(name.trim())
            if (dialog === 'delete') remove.mutate()
          }} className="space-y-4">
          <h2 className="text-lg font-semibold">{dialog === 'rename' ? 'Rename chat' : 'Delete chat?'}</h2>
          {dialog === 'rename' ? (
            <input aria-label="Chat name" autoFocus required maxLength={250} value={name}
              onChange={(event) => setName(event.target.value)} disabled={pending}
              className="w-full rounded-xl border border-neutral-300 px-3 py-2 outline-none focus:border-neutral-900" />
          ) : (
            <p className="text-sm text-neutral-600">Delete “{title}” and its messages? Saved trips will still be available.</p>
          )}
          {error && <p role="alert" className="text-sm text-red-600">{error.message}</p>}
          <div className="flex justify-end gap-2">
            <button type="button" disabled={pending} onClick={close} className="rounded-full border px-4 py-2 text-sm font-medium">Cancel</button>
            <button type="submit" disabled={pending || (dialog === 'rename' && !name.trim())}
              className={`rounded-full px-4 py-2 text-sm font-semibold text-white disabled:opacity-50 ${dialog === 'delete' ? 'bg-red-600' : 'bg-neutral-900'}`}>
              {pending ? 'Please wait…' : dialog === 'rename' ? 'Save' : 'Delete chat'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  )
}
