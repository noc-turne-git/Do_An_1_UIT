import { useEffect, useState } from 'react'
import { Heart, Pencil, Trash2 } from 'lucide-react'
import type { FavoriteAnswer, FavoriteCard } from '../services/chatApi'
import { favoriteLabels } from '../services/favoriteInteraction'

const statuses = {
  confirmed: 'Đã xác nhận',
  cancelled: 'Đã hủy',
  expired: 'Đã hết hạn',
  conflict: 'Thao tác không còn áp dụng được',
}

const actionIcons = { add: Heart, update: Pencil, delete: Trash2 }

export function FavoriteConfirmationCard({ card, revision, disabled, onAnswer }: {
  card: FavoriteCard
  revision?: number
  disabled: boolean
  onAnswer: (card: FavoriteCard, decision: FavoriteAnswer['decision']) => void
}) {
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(card.expires_at) - Date.now()))
    return () => clearTimeout(timer)
  }, [card.expires_at])
  const status = card.status !== 'pending' ? card.status
    : expired ? 'expired'
    : revision !== undefined && revision !== card.revision ? 'conflict' : 'pending'
  const label = favoriteLabels[card.action]
  const Icon = actionIcons[card.action]
  const isDelete = card.action === 'delete'

  return <section aria-label={`${label} địa điểm yêu thích`}
    className="mt-3 space-y-3 rounded-2xl border border-slate-200 bg-slate-50/70 p-3 text-slate-800 shadow-sm sm:p-4">
    <div className="flex items-center gap-3">
      <span className={`grid size-10 shrink-0 place-items-center rounded-xl ${isDelete ? 'bg-rose-100 text-rose-700' : 'bg-emerald-100 text-emerald-800'}`}>
        <Icon aria-hidden="true" className="size-5" />
      </span>
      <div className="min-w-0">
        <p className="text-xs font-medium text-slate-600">{label} địa điểm yêu thích</p>
        <p className="wrap-anywhere font-semibold text-slate-900">{card.place_name}</p>
      </div>
    </div>
    {card.action !== 'add' && <p className="wrap-anywhere whitespace-pre-wrap rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">Ghi chú hiện tại: {card.current_note ?? 'Chưa có'}</p>}
    {(card.action === 'update' || card.proposed_note !== null) &&
      <p className="wrap-anywhere whitespace-pre-wrap rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">Ghi chú mới: {card.proposed_note ?? 'Xóa ghi chú'}</p>}
    {status === 'pending' ? <div className="flex flex-wrap gap-2">
      <button type="button" disabled={disabled} onClick={() => onAnswer(card, 'confirm')}
        className={`min-h-9 rounded-lg px-4 py-2 text-sm font-medium text-white transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 ${isDelete ? 'bg-rose-700 outline-rose-700 enabled:hover:bg-rose-800' : 'bg-emerald-800 outline-emerald-800 enabled:hover:bg-emerald-900'}`}>{label}</button>
      <button type="button" disabled={disabled} onClick={() => onAnswer(card, 'cancel')}
        className="min-h-9 rounded-lg border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 outline-slate-600 transition-colors enabled:hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50">Hủy</button>
    </div> : <p role="status" className={`w-fit rounded-lg px-2.5 py-1 text-sm font-medium ${status === 'confirmed' ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-100 text-slate-700'}`}>{statuses[status]}</p>}
  </section>
}
