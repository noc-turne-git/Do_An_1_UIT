import { useEffect, useRef } from 'react'
import { Sparkles } from 'lucide-react'

const personalities = [
  { value: 'casual', label: 'Thoải mái', description: 'Vui vẻ, biến việc lên kế hoạch thành trải nghiệm thú vị.' },
  { value: 'neutral', label: 'Trung tính', description: 'Rõ ràng, có tổ chức và hữu ích. Đưa ra nhận định khi được hỏi.' },
  { value: 'professional', label: 'Chuyên nghiệp', description: 'Chuyên nghiệp, hiệu quả và lịch sự.' },
] as const

export type Personality = typeof personalities[number]['value']

export function PersonalityStep({ value, onChange }: { value: Personality; onChange: (value: Personality) => void }) {
  const headingRef = useRef<HTMLHeadingElement>(null)
  useEffect(() => { headingRef.current?.focus() }, [])

  return (
    <div className="personality-content">
      <div className="onboarding-logo" aria-hidden="true"><Sparkles size={30} fill="currentColor" /></div>
      <h1 id="onboarding-title" ref={headingRef} tabIndex={-1}>Bạn muốn trợ lý trò chuyện theo phong cách nào?</h1>
      <fieldset className="personality-options">
        <legend>Phong cách trò chuyện</legend>
        {personalities.map((personality) => (
          <label key={personality.value} className="personality-option">
            <input type="radio" name="personality" value={personality.value} checked={value === personality.value} onChange={() => onChange(personality.value)} />
            <span className="personality-card"><strong>{personality.label}</strong><span>{personality.description}</span></span>
          </label>
        ))}
      </fieldset>
    </div>
  )
}
