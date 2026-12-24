import { useState } from 'react'
import { MoreHorizontal, Pencil, Trash2 } from 'lucide-react'
import { Modal } from '../../../components/Modal'
import { useDeleteTrip, useUpdateTrip } from '../hooks/useTrips'
import type { Trip } from '../types'

export function TripManagementActions({ trip, onDeleted }: { trip: Trip; onDeleted: () => void }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [dialog, setDialog] = useState<'rename' | 'delete' | null>(null)
  const [name, setName] = useState(trip.name)
  const rename = useUpdateTrip()
  const remove = useDeleteTrip()
  const pending = rename.isPending || remove.isPending
  const error = dialog === 'rename' ? rename.error : remove.error
  const close = () => { if (!pending) setDialog(null) }
  const open = (action: 'rename' | 'delete') => {
    setMenuOpen(false)
    rename.reset()
    remove.reset()
    setName(trip.name)
    setDialog(action)
  }

  return <div className="relative shrink-0">
    <button type="button" aria-label={`Trip options for ${trip.name}`} aria-expanded={menuOpen}
      onClick={() => setMenuOpen((current) => !current)}
      className="grid h-8 w-8 place-items-center rounded-lg text-neutral-500 hover:bg-neutral-200">
      <MoreHorizontal size={19} aria-hidden="true" />
    </button>
    {menuOpen && <>
      <button type="button" aria-label="Close trip options" className="fixed inset-0 z-10 cursor-default" onClick={() => setMenuOpen(false)} />
      <div className="absolute right-0 top-full z-20 w-36 rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
        <button type="button" onClick={() => open('rename')} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm hover:bg-neutral-100"><Pencil size={15} /> Rename</button>
        <button type="button" onClick={() => open('delete')} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-red-600 hover:bg-red-50"><Trash2 size={15} /> Delete</button>
      </div>
    </>}
    <Modal open={dialog !== null} onClose={close} className="!max-w-sm">
      <form role="dialog" aria-modal="true" aria-label={dialog === 'rename' ? 'Rename trip' : 'Delete trip'}
        className="space-y-4" onSubmit={(event) => {
          event.preventDefault()
          if (pending) return
          if (dialog === 'rename' && name.trim()) rename.mutate({ id: trip.id, changes: { name: name.trim() } }, { onSuccess: () => setDialog(null) })
          if (dialog === 'delete') remove.mutate(trip.id, { onSuccess: () => { setDialog(null); onDeleted() } })
        }}>
        <h2 className="text-lg font-semibold">{dialog === 'rename' ? 'Rename trip' : 'Delete trip?'}</h2>
        {dialog === 'rename'
          ? <input aria-label="Trip name" autoFocus required maxLength={250} value={name} disabled={pending}
              onChange={(event) => setName(event.target.value)} className="w-full rounded-xl border border-neutral-300 px-3 py-2 outline-none focus:border-neutral-900" />
          : <p className="text-sm text-neutral-600">Delete “{trip.name}”, its itinerary and linked chats? This cannot be undone.</p>}
        {error && <p role="alert" className="text-sm text-red-600">{error.message}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" disabled={pending} onClick={close} className="rounded-full border px-4 py-2 text-sm font-medium">Cancel</button>
          <button type="submit" disabled={pending || (dialog === 'rename' && !name.trim())}
            className={`rounded-full px-4 py-2 text-sm font-semibold text-white disabled:opacity-50 ${dialog === 'delete' ? 'bg-red-600' : 'bg-neutral-900'}`}>
            {pending ? 'Please wait…' : dialog === 'rename' ? 'Save' : 'Delete trip'}
          </button>
        </div>
      </form>
    </Modal>
  </div>
}
