import { Button } from '../../../components/Button'
import { Modal } from '../../../components/Modal'
import { TripFieldModals } from './TripFieldModals'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { clearSessionDraft, sessionDraftKey, useSessionDraft } from '../../../hooks/useSessionDraft'
import type { Party, TripFieldChanges } from './tripFieldModalTypes'

export type NewTripInput = { name: string; destination: string; when: string; budget: string; travelers: number; adults?: number; children?: number; infants?: number; pets?: number; prompt: string }

export function NewTripModal({ open, onClose, onCreate, isPending = false }: {
  open: boolean
  onClose: () => void
  onCreate: (input: NewTripInput) => void
  isPending?: boolean
}) {
  const userId = useAuthStore((state) => state.user?.id ?? 'anonymous')
  const draftKey = sessionDraftKey(userId, 'new-trip')
  const [prompt, setPrompt] = useSessionDraft(`${draftKey}:prompt`, '')
  const [destination, setDestination] = useSessionDraft(`${draftKey}:destination`, '')
  const [when, setWhen] = useSessionDraft(`${draftKey}:when`, '')
  const [travelers, setTravelers] = useSessionDraft(`${draftKey}:travelers`, 1)
  const [travelerParty, setTravelerParty] = useSessionDraft<Party>(`${draftKey}:traveler-party`, { adults: 1, children: 0, infants: 0, pets: 0 })
  const [budget, setBudget] = useSessionDraft(`${draftKey}:budget`, 'Any budget')
  const [field, setField] = useSessionDraft<'Where' | 'When' | 'Who' | 'Budget' | null>(`${draftKey}:field`, null)
  const submit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const place = destination.trim()
    onCreate({ name: place ? `${place} trip` : 'New trip', destination: place || 'Destination to be decided', when: when || 'Dates flexible', budget, travelers, adults: travelerParty.adults, children: travelerParty.children, infants: travelerParty.infants, pets: travelerParty.pets, prompt: prompt.trim() })
    if (!isPending) {
      setPrompt('')
      setDestination('')
      setWhen('')
      setTravelers(1)
      setTravelerParty({ adults: 1, children: 0, infants: 0, pets: 0 })
      setBudget('Any budget')
      setField(null)
      clearSessionDraft(draftKey)
    }
  }

  const saveField = (changes: TripFieldChanges) => {
    if (changes.destination !== undefined) setDestination(changes.destination)
    if (changes.when !== undefined) setWhen(changes.when)
    if (changes.budget !== undefined) setBudget(changes.budget)
    if (changes.travelers !== undefined) setTravelers(changes.travelers)
    if (changes.adults !== undefined || changes.children !== undefined) {
      setTravelerParty((current) => ({
        ...current,
        adults: changes.adults ?? current.adults,
        children: changes.children ?? current.children,
        infants: changes.infants ?? current.infants,
        pets: changes.pets ?? current.pets,
      }))
    }
    setField(null)
  }
  return <>
  <Modal open={open && field === null} onClose={onClose}>
    <form onSubmit={submit} className="space-y-5">
      <header className="flex items-start justify-between gap-4"><div><p className="text-sm font-medium text-neutral-500">New trip</p><h2 className="mt-1 text-2xl font-semibold tracking-tight">What should I keep in mind?</h2></div><button type="button" onClick={onClose} aria-label="Close" className="grid h-9 w-9 shrink-0 place-items-center rounded-full hover:bg-neutral-100">×</button></header>
      <label className="block text-sm font-medium">Trip ideas or requests<textarea value={prompt} onChange={(event) => setPrompt(event.target.value.slice(0, 2000))} maxLength={2000} rows={3} placeholder="Somewhere warm with 3 kids..." className="mt-2 w-full resize-y rounded-xl border border-neutral-200 p-3 font-normal"/><span className="mt-1 block text-right text-xs text-neutral-400">{prompt.length}/2000</span></label>
      <div className="divide-y divide-neutral-100 overflow-hidden rounded-2xl border border-neutral-200">{([['Where', destination || 'Select destination'], ['When', when || 'Select dates'], ['Who', `${travelers} ${travelers === 1 ? 'traveler' : 'travelers'}`], ['Budget', budget === 'Any budget' ? 'Set budget' : budget]] as const).map(([label, value]) => <button type="button" key={label} onClick={() => setField(label)} className="flex w-full items-center justify-between gap-4 px-4 py-3 text-left hover:bg-neutral-50"><span className="text-sm text-neutral-500">{label}</span><span className={`truncate text-sm ${value !== 'Select destination' && value !== 'Select dates' && value !== 'Set budget' ? 'font-medium text-neutral-900' : 'text-neutral-400'}`}>{value}<span className="ml-3 text-neutral-400">›</span></span></button>)}</div>
      <div className="flex justify-end gap-2 border-t border-neutral-100 pt-4"><Button type="button" onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" disabled={isPending || (!destination.trim() && !prompt.trim())}>{isPending ? 'Creating...' : 'Start planning'}</Button></div>
    </form>
  </Modal>
  <TripFieldModals draftKey={`${draftKey}:fields`} field={open ? field : null} destination={destination} when={when} budget={budget} travelerCount={travelers} travelerParty={travelerParty} onClose={() => setField(null)} onSave={saveField}/>
  </>
}
