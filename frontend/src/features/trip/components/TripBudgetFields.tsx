import { useMemo } from 'react'
import { Check } from 'lucide-react'
import { useSessionDraft } from '../../../hooks/useSessionDraft'
import { actionClass, budgetOptions, budgetPriorityOptions, budgetScopeOptions, closeClass, type Budget, type BudgetPriority, type BudgetScope } from './tripFieldModalTypes'

type Props = { draftKey?: string; currency?: string; budget: string; onClose: () => void; onSave: (budget: string) => void }

const scopeLabel: Record<BudgetScope, string> = { whole_trip: 'Cả nhóm', per_person: 'Mỗi người' }
const priorityLabel: Record<BudgetPriority, string> = { balanced: 'Cân bằng', food: 'Ăn uống', lodging: 'Chỗ ở', experiences: 'Trải nghiệm', shopping: 'Mua sắm' }

function parseBudget(value: string) {
  const amount = value.match(/(?:^|\D)(\d{1,3}(?:[.,]\d{3})+|\d+)(?:\D|$)/)?.[1]?.replace(/[.,]/g, '') ?? ''
  const scope: BudgetScope = /mỗi người|per_person/i.test(value) ? 'per_person' : 'whole_trip'
  const priority = (Object.entries(priorityLabel).find(([, label]) => value.includes(label))?.[0] ?? 'balanced') as BudgetPriority
  return { amount: /any budget|chưa xác định/i.test(value) ? '' : amount, scope, priority }
}

function formatAmount(value: string) {
  const digits = value.replace(/\D/g, '')
  return digits ? Number(digits).toLocaleString('vi-VN') : ''
}

function serializeBudget(amount: string, scope: BudgetScope, priority: BudgetPriority, currency: string) {
  const amountText = amount ? formatAmount(amount) + ' ' + currency : 'Chưa xác định'
  return amountText + ' · ' + scopeLabel[scope] + ' · Ưu tiên: ' + priorityLabel[priority]
}

export function TripBudgetFields({ draftKey, currency = 'VND', budget, onClose, onSave }: Props) {
  const initial = useMemo(() => parseBudget(budget), [budget])
  const [amount, setAmount] = useSessionDraft(draftKey && draftKey + ':amount', initial.amount)
  const [scope, setScope] = useSessionDraft<BudgetScope>(draftKey && draftKey + ':scope', initial.scope)
  const [priority, setPriority] = useSessionDraft<BudgetPriority>(draftKey && draftKey + ':priority', initial.priority)
  const isValidAmount = !amount || (/^\d+$/.test(amount) && Number.isSafeInteger(Number(amount)))

  return <div className="space-y-5">
    <div className="flex items-center justify-between"><button type="button" onClick={onClose} className={closeClass} aria-label="Close">×</button><div className="text-center"><h2 className="text-xl font-semibold">Budget</h2><p className="text-sm text-neutral-500">Set a budget for this trip</p></div><span className="w-9" /></div>
    <div>
      <label htmlFor="trip-budget-amount" className="text-sm font-medium text-neutral-900">Ngân sách dự kiến</label>
      <div className="relative mt-2"><input id="trip-budget-amount" type="text" inputMode="numeric" value={formatAmount(amount)} onChange={(event) => setAmount(event.target.value.replace(/\D/g, ''))} placeholder="Nhập số tiền" aria-describedby="trip-budget-hint" className="w-full rounded-xl border border-neutral-200 px-4 py-3 pr-16 text-base outline-none focus:border-neutral-500" /><span className="pointer-events-none absolute inset-y-0 right-4 flex items-center text-sm text-neutral-500">{currency}</span></div>
      <p id="trip-budget-hint" className="mt-1 text-xs text-neutral-500">Để trống nếu bạn chưa muốn đặt ngân sách.</p>
      <button type="button" role="checkbox" aria-label="Chưa xác định" aria-checked={!amount} onClick={() => setAmount('')} className="mt-3 flex items-center gap-2 rounded-md text-sm text-neutral-700 outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/20"><span aria-hidden="true" className={'grid h-5 w-5 place-items-center rounded-md border ' + (!amount ? 'border-neutral-900 bg-neutral-900 text-white' : 'border-neutral-300 bg-white')}>{!amount && <Check size={13} strokeWidth={3} />}</span>Chưa xác định</button>
    </div>
    <fieldset><legend className="text-sm font-medium text-neutral-900">Ngân sách tính theo</legend><div className="mt-2 grid grid-cols-2 gap-2" role="radiogroup" aria-label="Budget scope">{budgetScopeOptions.map((option) => <button key={option.id} type="button" role="radio" aria-checked={scope === option.id} onClick={() => setScope(option.id)} className={'rounded-xl border p-3 text-left transition ' + (scope === option.id ? 'border-neutral-900 bg-neutral-50' : 'border-neutral-200 hover:bg-neutral-50')}><span className="block text-sm font-semibold">{option.label}</span><span className="mt-1 block text-xs text-neutral-500">{option.description}</span></button>)}</div></fieldset>
    <fieldset><legend className="text-sm font-medium text-neutral-900">Ưu tiên chi tiêu</legend><div className="mt-2 flex flex-wrap gap-2" role="radiogroup" aria-label="Spending priority">{budgetPriorityOptions.map((option) => <button key={option.id} type="button" role="radio" aria-checked={priority === option.id} onClick={() => setPriority(option.id)} className={'rounded-full border px-3.5 py-2 text-sm transition ' + (priority === option.id ? 'border-neutral-900 bg-neutral-900 text-white' : 'border-neutral-200 hover:bg-neutral-50')}>{option.label}</button>)}</div></fieldset>
    <div className="flex justify-end"><button type="button" disabled={!isValidAmount} onClick={() => onSave(serializeBudget(amount, scope, priority, currency))} className={actionClass}>Update</button></div>
  </div>
}

export function LegacyTripBudgetFields({ draftKey, currency, budget, onClose, onSave }: Props) {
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
