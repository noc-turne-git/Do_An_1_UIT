import { preferenceLabel } from './preferenceLabels'
import { useEffect, useRef } from 'react'
import { Sparkles } from 'lucide-react'

const companions = ['Solo', 'Couple', 'Family', 'Friends'] as const
const budgets = ['$ On a budget', '$$ Sensibly priced', '$$$ Upscale', '$$$$ Luxury'] as const
const splurges = ['Stay', 'Restaurants', 'Experiences', 'Other'] as const

export type TravelStylePreferences = {
  companions: string[]
  budget: string
  splurges: string[]
  other: string
}

export function TravelStyleStep({ value, onChange }: { value: TravelStylePreferences; onChange: (value: TravelStylePreferences) => void }) {
  const headingRef = useRef<HTMLHeadingElement>(null)
  useEffect(() => { headingRef.current?.focus() }, [])

  function toggle(group: 'companions' | 'splurges', option: string) {
    onChange({ ...value, [group]: value[group].includes(option) ? value[group].filter((item) => item !== option) : [...value[group], option] })
  }

  return <div className="personality-content next-trip-content travel-style-content">
    <div className="onboarding-logo" aria-hidden="true"><Sparkles size={30} fill="currentColor" /></div>
    <h1 id="onboarding-title" tabIndex={-1} ref={headingRef}>Chia sẻ đôi nét về phong cách du lịch của bạn.</h1>
    <p className="travel-style-intro">Điều gì quan trọng với bạn khi đi du lịch?</p>
    <fieldset className="travel-style-group">
      <legend>Bạn thường đi du lịch cùng ai?</legend>
      <div className="travel-style-options">
        {companions.map((option) => <label className="travel-style-option" key={option}>
          <input type="checkbox" checked={value.companions.includes(option)} onChange={() => toggle('companions', option)} />
          <span>{preferenceLabel(option)}</span>
        </label>)}
      </div>
    </fieldset>
    <fieldset className="travel-style-group">
      <legend>Bạn thường chọn mức chi tiêu nào khi du lịch?</legend>
      <div className="travel-style-options">
        {budgets.map((option) => <label className="travel-style-option" key={option}>
          <input type="radio" name="travel-budget" value={option} checked={value.budget === option} onChange={() => onChange({ ...value, budget: option })} />
          <span>{preferenceLabel(option)}</span>
        </label>)}
      </div>
    </fieldset>
    <fieldset className="travel-style-group">
      <legend>Bạn sẵn sàng chi thêm cho những khoản nào?</legend>
      <div className="travel-style-options">
        {splurges.map((option) => <label className="travel-style-option" key={option}>
          <input type="checkbox" checked={value.splurges.includes(option)} onChange={() => toggle('splurges', option)} />
          <span>{preferenceLabel(option)}</span>
        </label>)}
      </div>
      {value.splurges.includes('Other') && <input className="travel-style-other" aria-label="Mô tả khoản bạn sẵn sàng chi thêm" placeholder="Chia sẻ thêm" maxLength={500} value={value.other} onChange={(event) => onChange({ ...value, other: event.target.value })} />}
    </fieldset>
  </div>
}
