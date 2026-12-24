import { useSessionDraft } from '../../../hooks/useSessionDraft'
import { actionClass, budgetOptions, closeClass, type Budget } from './tripFieldModalTypes'

type Props = { draftKey?: string; currency?: string; budget: string; onClose: () => void; onSave: (budget: string) => void }

export function TripBudgetFields({ draftKey, currency, budget, onClose, onSave }: Props) {
  const [draft, setDraft] = useSessionDraft<Budget>(draftKey && `${draftKey}:range`, budgetOptions.find((item) => item.label === budget || item.symbols === budget)?.id ?? 'any')
  const [amount, setAmount] = useSessionDraft(draftKey && `${draftKey}:amount`, currency && /^\d+$/.test(budget) ? budget : '')

  return <div className="space-y-5">
    <div className="flex items-center justify-between"><button onClick={onClose} className={closeClass} aria-label="Close">×</button><div className="text-center"><h2 className="text-xl font-semibold">Budget</h2><p className="text-sm text-neutral-500">Select your budget range</p></div><span className="w-9" /></div>
    <div role="radiogroup" aria-label="Budget range" className="space-y-1">{budgetOptions.map((option) => <button type="button" key={option.id} role="radio" aria-checked={!amount && draft === option.id} onClick={() => { setDraft(option.id); setAmount('') }} className="flex w-full items-center gap-4 rounded-xl p-4 text-left hover:bg-neutral-50"><span className={`grid h-5 w-5 place-items-center rounded-full border ${!amount && draft === option.id ? 'border-neutral-950' : 'border-neutral-300'}`}>{!amount && draft === option.id && <span className="h-2.5 w-2.5 rounded-full bg-neutral-950" />}</span><span className="flex flex-1 items-center justify-between"><strong className="text-sm">{option.label}</strong>{option.symbols && <span className="text-sm text-neutral-500">{option.symbols}</span>}</span></button>)}</div>
    {currency && <label className="block text-sm">Trip budget ({currency})
      <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} value={amount}
        onChange={(e) => setAmount(e.target.value)} className="mt-2 w-full rounded-xl border border-neutral-200 px-4 py-3"/>
    </label>}
    <div className="flex justify-end"><button disabled={!!amount && (!/^\d+$/.test(amount) || !Number.isSafeInteger(Number(amount)))} onClick={() => onSave(amount || budgetOptions.find((item) => item.id === draft)?.label || 'Any budget')} className={actionClass}>Update</button></div>
  </div>
}
