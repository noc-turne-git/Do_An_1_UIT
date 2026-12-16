import { useEffect, useId, useRef } from 'react'
import { Plus } from 'lucide-react'
import { Button } from '../../../components/Button'

type Props = {
  open: boolean
  note: string
  saving: boolean
  error: boolean
  onToggle: () => void
  onClose: () => void
  onChange: (text: string) => void
  onSave: () => void
}

export function TripNoteComposer({ open, note, saving, error, onToggle, onClose, onChange, onSave }: Props) {
  const id = useId()
  const anchor = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    function dismiss(event: PointerEvent) {
      if (!anchor.current?.contains(event.target as Node)) onClose()
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [open, onClose])

  function close() {
    onClose()
    trigger.current?.focus()
  }

  return <div ref={anchor} className="relative">
    <button ref={trigger} type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={onToggle}
      className="inline-flex h-8 cursor-pointer items-center gap-2 rounded-full border border-slate-200 bg-white px-3.5 text-xs font-medium text-neutral-900 hover:bg-neutral-50">
      <Plus className="mr-1 h-3.5 w-3.5"/>Add note
    </button>
    {open && <form id={id} aria-label="Add note" className="absolute right-0 top-full z-20 mt-2 w-[min(18rem,calc(100vw-7rem))] rounded-2xl border border-slate-200 bg-white p-4 shadow-xl"
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation()
          close()
        }
      }}
      onSubmit={(event) => {
        event.preventDefault()
        if (note.trim() && !saving) {
          trigger.current?.focus()
          onSave()
        }
      }}>
      <label htmlFor={id + '-text'} className="mb-2 block text-sm font-semibold text-slate-900">Trip note</label>
      <textarea id={id + '-text'} maxLength={5000} autoFocus disabled={saving}
        value={note} onChange={(event) => onChange(event.target.value)} placeholder="Add a trip note"
        className="block min-h-28 w-full resize-y rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-sm focus:border-slate-500 focus:outline-none"/>
      {error && <p role="alert" className="mt-2 text-xs text-red-700">Could not save your note. Try again.</p>}
      <div className="mt-3 flex flex-wrap justify-end gap-1">
        <Button type="button" variant="quiet" onClick={close}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={!note.trim() || saving}>Save note</Button>
      </div>
    </form>}
  </div>
}
