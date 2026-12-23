import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Minus, Plus, X } from 'lucide-react'
import './WhoModal.css'

export type Travelers = { adults: number; children: number; infants: number; pets: number }
const rows = [
  { key: 'adults', label: 'Người lớn', description: 'Từ 13 tuổi trở lên', englishLabel: 'Adults', englishDescription: 'Ages 13 and up', min: 1 },
  { key: 'children', label: 'Trẻ em', description: 'Từ 2 đến 12 tuổi', englishLabel: 'Children', englishDescription: 'Ages 2 to 12', min: 0 },
  { key: 'infants', label: 'Em bé', description: 'Dưới 2 tuổi', englishLabel: 'Infants', englishDescription: 'Under age 2', min: 0 },
  { key: 'pets', label: 'Thú cưng', description: 'Bạn có mang theo động vật hỗ trợ?', englishLabel: 'Pets', englishDescription: 'Are you bringing a service animal?', min: 0 },
] as const

export function WhoModal({ value, onSave, onClose, language = 'vi' }: { value: Travelers; onSave: (value: Travelers) => void; onClose: () => void; language?: 'vi' | 'en' }) {
  const copy = language === 'en' ? {
    travelers: "Travelers",
    update: "Update",
    close: "Close traveler picker",
  } : {
    travelers: "Người đi cùng",
    update: "Cập nhật",
    close: "Đóng chọn người đi cùng",
  }
  const dialogRef = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState<Travelers>({ ...value, adults: Math.max(1, value.adults) })
  const total = draft.adults + draft.children + draft.infants

  useEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  return createPortal(
    <dialog ref={dialogRef} className="preferences-who-modal" aria-labelledby="who-title" onCancel={(event) => { event.preventDefault(); onClose() }} onClick={(event) => {
      if (event.target !== event.currentTarget) return
      const bounds = event.currentTarget.getBoundingClientRect()
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) onClose()
    }}>
      <header>
        <button type="button" className="who-close" aria-label={copy.close} onClick={onClose}><X size={20} /></button>
        <h2 id="who-title">{copy.travelers}</h2>
        <p aria-live="polite">{total} {language === 'en' ? (total === 1 ? 'traveler' : 'travelers') : 'người'}</p>
      </header>
      <div className="who-body">
        {rows.map(row => {
          const { key, min } = row
          const label = language === 'en' ? row.englishLabel : row.label
          const description = language === 'en' ? row.englishDescription : row.description
          return <div className="who-row" key={key}>
          <div className="who-label"><strong>{label}</strong><span>{description}</span></div>
          <div className="who-counter" role="group" aria-label={label}>
            <button type="button" aria-label={`${language === 'en' ? 'Decrease' : 'Giảm số'} ${label.toLowerCase()}`} disabled={draft[key] <= min} onClick={() => setDraft((current) => ({ ...current, [key]: Math.max(min, current[key] - 1) }))}><Minus size={20} /></button>
            <output aria-live="polite" aria-label={`${language === 'en' ? 'Number of' : 'Số'} ${label.toLowerCase()}`}>{draft[key]}</output>
            <button type="button" aria-label={`${language === 'en' ? 'Increase' : 'Tăng số'} ${label.toLowerCase()}`} disabled={draft[key] >= 99} onClick={() => setDraft((current) => ({ ...current, [key]: Math.min(99, current[key] + 1) }))}><Plus size={20} /></button>
          </div>
        </div>
        })}
      </div>
      <footer><button type="button" className="who-update" onClick={() => onSave(draft)}>{copy.update}</button></footer>
    </dialog>, document.body,
  )
}
