import { Modal } from '../../../components/Modal'
import { TripBudgetFields } from './TripBudgetFields'
import { TripTravelerFields } from './TripTravelerFields'
import { TripWhenFields } from './TripWhenFields'
import { TripWhereFields } from './TripWhereFields'
import type { TripField, TripFieldChanges } from './tripFieldModalTypes'
import { clearSessionDraft } from '../../../hooks/useSessionDraft'

type Props = {
  draftKey?: string
  field: TripField | null
  destination: string
  when: string
  currency?: string
  budget: string
  travelerCount: number
  onClose: () => void
  onSave: (values: TripFieldChanges) => void
}

export function TripFieldModals({
  draftKey,
  field,
  destination,
  when,
  budget,
  currency,
  travelerCount,
  onClose,
  onSave,
}: Props) {
  if (!field) return null
  const fieldDraftKey = draftKey ? `${draftKey}:${field}` : undefined
  const save = (values: TripFieldChanges) => {
    onSave(values)
    if (fieldDraftKey) clearSessionDraft(fieldDraftKey)
  }
  const close = () => {
    if (fieldDraftKey) clearSessionDraft(fieldDraftKey)
    onClose()
  }

  return (
    <Modal open onClose={close} className={field === 'When' ? 'sm:max-w-4xl sm:p-7' : field === 'Where' ? 'sm:max-w-2xl sm:p-7' : ''}>
      {field === 'Where' && <TripWhereFields key={destination} draftKey={fieldDraftKey} destination={destination} onClose={close} onSave={(value) => save({ destination: value })} />}
      {field === 'When' && <TripWhenFields draftKey={fieldDraftKey} when={when} onClose={close} onSave={(value) => save({ when: value })} />}
      {field === 'Who' && <TripTravelerFields key={travelerCount} draftKey={fieldDraftKey} travelerCount={travelerCount} onClose={close} onSave={(value) => save({ travelers: value })} />}
      {field === 'Budget' && <TripBudgetFields draftKey={fieldDraftKey} currency={currency} budget={budget} onClose={close} onSave={(value) => save({ budget: value })} />}
    </Modal>
  )
}
