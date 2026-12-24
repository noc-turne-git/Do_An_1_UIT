import { ArrowUpRight, Bike, BusFront, CalendarDays, CarFront, ChartNoAxesColumn, Compass, Footprints, MapPin, Motorbike, Route, UsersRound, Wallet, type LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import type { ChatDestinationOption, ChatItineraryBudget, ChatTripRequest } from '../services/chatApi'
import { tripFacts } from '../services/tripFacts'

const transportNames: Record<string, string> = {
  walking: 'Đi bộ', walk: 'Đi bộ', bicycle: 'Xe đạp', motorbike: 'Xe máy', car: 'Ô tô',
  taxi: 'Taxi', bus: 'Xe buýt', public_transport: 'Phương tiện công cộng',
}
const transportIcons: Partial<Record<string, LucideIcon>> = {
  walking: Footprints, walk: Footprints, 'đi bộ': Footprints,
  bicycle: Bike, bike: Bike, 'xe đạp': Bike, 'đạp xe': Bike,
  motorbike: Motorbike, motorcycle: Motorbike, scooter: Motorbike, 'xe máy': Motorbike, 'mô tô': Motorbike,
  car: CarFront, taxi: CarFront, 'ô tô': CarFront, 'xe ô tô': CarFront, 'xe hơi': CarFront,
  bus: BusFront, public_transport: BusFront, 'xe buýt': BusFront, 'xe bus': BusFront, 'phương tiện công cộng': BusFront,
}
const paceNames: Record<string, string> = { relaxed: 'Thư thả', balanced: 'Cân bằng', fast: 'Nhiều hoạt động', intensive: 'Nhiều hoạt động' }
const interestNames: Record<string, string> = {
  nature: 'Thiên nhiên', food: 'Ẩm thực', photography: 'Chụp ảnh', culture: 'Văn hóa', history: 'Lịch sử',
  relaxation: 'Nghỉ dưỡng', adventure: 'Khám phá', shopping: 'Mua sắm',
}
const scopeNames: Record<string, string> = {
  whole_trip: 'Cả chuyến đi', per_person: 'Mỗi người', per_person_per_day: 'Mỗi người mỗi ngày', group_per_day: 'Cả nhóm mỗi ngày',
}

function shortDate(value: string) {
  return value.split('-').reverse().join('/')
}

function money(amount: number, currency: string) {
  return `${amount.toLocaleString('vi-VN')} ${currency === 'VND' ? '₫' : currency}`
}

type OverviewDetail = { label: string; icon: LucideIcon; value: ReactNode }

export function ChatTripOverviewCard({ destination, timing, details, interests, avoidances }: {
  destination?: string | null; timing?: string; details: OverviewDetail[]; interests: string[]; avoidances: string[]
}) {
  const groups = [{ label: 'Sở thích', items: interests }, { label: 'Cần tránh', items: avoidances }]
    .filter(({ items }) => items.length > 0)
  if (!destination && !timing && !details.length && !groups.length) return null
  return (
    <section aria-label="Chuyến đi hiện tại" className="chat-trip-overview min-w-0 overflow-hidden rounded-2xl border border-[#dce7dc] bg-white text-[#203a2b] shadow-[0_5px_20px_#24452b0a]">
      <header className="relative flex items-center justify-between gap-4 overflow-hidden bg-gradient-to-br from-[#183c31] to-[#40715a] px-4 py-4 text-white sm:px-5">
        <div className="min-w-0">
          <p className="flex items-center gap-1.5 text-xs font-medium text-[#d8e8dd]"><MapPin size={14} aria-hidden="true" /> Chuyến đi hiện tại</p>
          {destination && <h2 className="mt-1 break-words text-[23px] leading-tight font-semibold tracking-tight">{destination}</h2>}
          {timing && <p className="mt-2 flex items-start gap-2 text-xs leading-5 text-[#eaf3ed]">
            <CalendarDays size={15} className="mt-0.5 shrink-0" aria-hidden="true" />{timing}
          </p>}
        </div>
        <Compass size={56} strokeWidth={0.9} className="shrink-0 text-white/35" aria-hidden="true" />
      </header>
      {(details.length > 0 || groups.length > 0) && <div className="space-y-3 p-3 sm:p-4">
        {details.length > 0 && (
          <dl className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,130px),1fr))] gap-2">
            {details.map(({ label, icon: Icon, value }, index) => <div key={index} className="min-w-0 rounded-xl border border-[#e8eee7] p-3">
              <dt className="flex gap-2 text-xs text-[#52705a]"><Icon size={15} aria-hidden="true" /> {label}</dt>
              <dd className="mt-1 break-words text-sm font-semibold">{value}</dd>
            </div>)}
          </dl>
        )}
        {groups.map(({ label, items }) => <div key={label}>
          <p className="mb-1.5 text-xs font-medium text-[#52705a]">{label}</p>
          <ul className="flex flex-wrap gap-1.5">
            {items.map((item, index) => <li key={index} className="max-w-full rounded-full border border-[#dce8dc] bg-[#f5f8f4] px-2.5 py-1 text-xs font-medium break-words">{item}</li>)}
          </ul>
        </div>)}
      </div>}
    </section>
  )
}

export function ChatTripOverview({ request }: { request: ChatTripRequest }) {
  const facts = tripFacts(request)
  const { start, end, duration, count, adults, children, budget, budgetScope, interests, avoidances, pace, transport } = facts
  const dates = start && end ? `${shortDate(start)}${start !== end ? ` – ${shortDate(end)}` : ''}`
    : start ? `Từ ${shortDate(start)}` : end ? `Đến ${shortDate(end)}` : ''
  const days = duration !== null ? `${duration} ngày` : ''
  const party = count !== null ? `${count} khách` : [adults !== null ? `${adults} người lớn` : '',
    children !== null ? `${children} trẻ em` : ''].filter(Boolean).join(' · ')
  const details: OverviewDetail[] = []
  if (budget?.amount != null) details.push({ label: 'Ngân sách', icon: Wallet, value: <>
    <span className="tabular-nums">{money(budget.amount, budget.currency)}</span>
    {budgetScope && scopeNames[budgetScope] && <span className="mt-1 block text-xs font-normal text-[#52705a]">{scopeNames[budgetScope]}</span>}
  </> })
  if (party) details.push({ label: 'Số khách', icon: UsersRound, value: party })
  if (transport.length) details.push({ label: 'Di chuyển', icon: Route, value: (
    <span className="flex flex-wrap gap-x-2 gap-y-1">
      {transport.map((mode, index) => {
        const Icon = transportIcons[mode.trim().toLocaleLowerCase('vi-VN')] ?? Route
        return <span key={index} className="inline-flex min-w-0 items-center gap-1.5">
          <Icon size={16} className="shrink-0 text-[#52705a]" aria-hidden="true" />
          <span className="break-words">{transportNames[mode] ?? mode}{index < transport.length - 1 ? ',' : ''}</span>
        </span>
      })}
    </span>
  ) })
  if (pace) details.push({ label: 'Nhịp độ', icon: Compass, value: paceNames[pace] ?? pace })

  return <ChatTripOverviewCard destination={facts.destination} timing={[days, dates].filter(Boolean).join(' · ')}
    details={details} interests={interests.map((interest) => interestNames[interest] ?? interest)} avoidances={avoidances} />
}

export function ChatDestinationChoices({ options, disabled, onSelect }: {
  options: ChatDestinationOption[]; disabled: boolean; onSelect: (option: ChatDestinationOption) => void
}) {
  if (!options.length) return null
  const ordered = [...options].sort((a, b) => (a.rank ?? 0) - (b.rank ?? 0))
  return (
    <section aria-label="Chọn điểm đến" className="ml-11 grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(100%,210px),1fr))] gap-3">
      {ordered.map((option, index) => {
        const label = index < 26 ? String.fromCharCode(65 + index) : String(index + 1)
        const location = [option.province, option.country].filter((part) => part && part !== option.city).join(' · ')
        return (
          <button key={option.option_id} type="button" disabled={disabled} aria-label={`Chọn ${option.city} (${label})`}
            onClick={() => onSelect(option)}
            className="group flex min-w-0 flex-col overflow-hidden rounded-2xl border border-[#dce7dc] bg-white text-left transition-colors hover:border-[#588065] hover:bg-[#f5f8f4] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#32613b] disabled:opacity-60">
            <span className="flex w-full items-center justify-between gap-2 bg-[#eff5ed] px-3.5 py-3 text-[#315e43]">
              <MapPin size={24} strokeWidth={1.5} aria-hidden="true" />
              <span className="grid h-7 w-7 place-items-center rounded-full border border-[#d2e2d3] bg-white text-xs font-semibold">{label}</span>
            </span>
            <span className="flex flex-1 flex-col gap-1.5 p-3.5">
              <strong className="text-base font-semibold break-words text-[#203a2b]">{option.city}</strong>
              {location && <span className="text-xs text-[#617363]">{location}</span>}
              {option.reason && <span className="mb-2 text-sm leading-relaxed break-words text-[#4c5b4e]">{option.reason}</span>}
              <span className="mt-auto flex items-center gap-1.5 text-xs font-semibold text-[#32613b]">Chọn điểm đến <ArrowUpRight size={15} aria-hidden="true" /></span>
            </span>
          </button>
        )
      })}
    </section>
  )
}

export function ChatBudgetChart({ itinerary }: { itinerary: ChatItineraryBudget }) {
  const days = itinerary.days.map((day) => ({ ...day, cost: day.price_status === 'UNKNOWN' ? null : day.flexible_cost ?? day.day_total_cost }))
  const lodging = itinerary.accommodation_total
  if (!days.some((day) => day.cost != null)) return null
  const maxCost = Math.max(1, ...days.map((day) => day.cost?.max ?? 0))
  return (
    <section aria-label="Chi phí theo ngày" className="ml-11 min-w-0 space-y-4 rounded-2xl border border-[#dce7dc] bg-white p-4 text-[#203a2b]">
      <header className="flex items-center gap-2">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[#edf5ee] text-[#32613b]"><ChartNoAxesColumn size={19} aria-hidden="true" /></span>
        <div>
          <h2 className="font-semibold">Chi phí theo ngày</h2>
          <p className="text-xs text-[#617363]">Ước tính trong phạm vi ngân sách{itinerary.budget_cost_categories && !itinerary.budget_cost_categories.includes('local_transport') ? ', chưa gồm di chuyển' : ''}</p>
        </div>
      </header>
      {lodging && <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-xs">
        <span className="font-medium">Lưu trú{itinerary.accommodation_nights ? ` · ${itinerary.accommodation_nights} đêm` : ''}</span>
        <span className="font-semibold tabular-nums">{lodging.min === lodging.max ? money(lodging.max, itinerary.currency)
          : `${lodging.min.toLocaleString('vi-VN')}–${money(lodging.max, itinerary.currency)}`}</span>
      </div>}
      <div className="space-y-3">
        {days.map(({ day, cost }) => <div key={day} className="space-y-1.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-xs">
            <span className="font-medium">Ngày {day}</span>
            <span className="font-semibold tabular-nums">{cost ? cost.min === cost.max ? money(cost.max, itinerary.currency)
              : `${cost.min.toLocaleString('vi-VN')}–${money(cost.max, itinerary.currency)}` : 'Chưa có giá'}</span>
          </div>
          {cost && <div aria-hidden="true" className="h-2.5 overflow-hidden rounded-full bg-[#f0f3ef]">
            <div className="relative h-full rounded-full bg-[#b8d3bd]" style={{ width: `${cost.max / maxCost * 100}%` }}>
              <div className="h-full rounded-full bg-[#427650]" style={{ width: `${cost.max ? cost.min / cost.max * 100 : 0}%` }} />
            </div>
          </div>}
        </div>)}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-[#617363]">
        <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm bg-[#427650]" /> Mức thấp</span>
        <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm bg-[#b8d3bd]" /> Khoảng đến mức cao</span>
      </div>
    </section>
  )
}
