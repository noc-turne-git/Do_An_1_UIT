export type OtherPreference = { option: 'Other'; text: string }
export type NextTripValue = {
  hasTrip?: boolean | null; description?: string; destination?: string; destinations?: string[]
  dateMode?: 'dates' | 'flexible'; startDate?: string; endDate?: string; flexibleDays?: number
  flexibleMonths?: string[]; adults?: number; children?: number; infants?: number; pets?: number
}
export type PreferenceValue = string | OtherPreference | NextTripValue
export type PreferenceItem = { path: string; value: PreferenceValue; id: string; revision: string }
export type PreferencePath = { overlay: string; choices: string[]; multiple: boolean; other: string | null; text_limit: number }
export type PreferenceInventory = {
  items: PreferenceItem[]; review_paths: string[]; legacy_values: Record<string, PreferenceValue[]>; legacy_rows?: Record<string, string[]>;
  revision: string; path_revisions: Record<string, string>; paths: Record<string, PreferencePath>
}
export type PreferenceCommand = { action: 'add'; path: string; value: PreferenceValue }
  | { action: 'update'; path: string; item_id: string; expected_revision: string; value: PreferenceValue }
  | { action: 'delete'; path: string; item_id: string; expected_revision: string }
export function preferenceText(value: PreferenceValue) {
  if (typeof value === 'string') return value
  if ('option' in value) return value.text
  if (value.hasTrip === false) return 'No upcoming trip planned'
  return [value.destination || value.destinations?.join(', '), value.description,
    value.dateMode === 'flexible' ? [value.flexibleDays && `${value.flexibleDays} ${value.flexibleDays === 1 ? 'day' : 'days'}`, value.flexibleMonths?.join(', ')].filter(Boolean).join(' · ') : [value.startDate, value.endDate].filter(Boolean).join(' – '),
    value.adults ? `${value.adults} ${value.adults === 1 ? 'adult' : 'adults'}, ${value.children ?? 0} ${value.children === 1 ? 'child' : 'children'}` : '',
    value.infants ? `${value.infants} ${value.infants === 1 ? 'infant' : 'infants'}` : '', value.pets ? `${value.pets} ${value.pets === 1 ? 'pet' : 'pets'}` : ''].filter(Boolean).join(' · ') || 'No details yet'
}
