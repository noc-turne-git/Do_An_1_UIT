import type { MapView } from './types'
import { normalizeMapSearch } from './model'

// Approximate city view centers, not place coordinates or geocoding results.
const views: { aliases: string[]; center: [number, number]; zoom: number }[] = [
  { aliases: ['da lat', 'dalat'], center: [108.442, 11.942], zoom: 12 },
  { aliases: ['da nang', 'danang'], center: [108.222, 16.067], zoom: 12 },
  { aliases: ['kyoto'], center: [135.768, 35.012], zoom: 12 },
  { aliases: ['lisbon', 'lisboa'], center: [-9.139, 38.722], zoom: 12 },
  { aliases: ['ha noi', 'hanoi'], center: [105.834, 21.028], zoom: 11 },
  { aliases: ['ho chi minh', 'sai gon', 'saigon'], center: [106.7, 10.776], zoom: 11 },
  { aliases: ['nha trang'], center: [109.196, 12.242], zoom: 12 },
  { aliases: ['hoi an'], center: [108.328, 15.88], zoom: 12 },
  { aliases: ['hue'], center: [107.59, 16.463], zoom: 12 },
  { aliases: ['phu quoc'], center: [103.99, 10.22], zoom: 10 },
  { aliases: ['vung tau'], center: [107.085, 10.346], zoom: 12 },
  { aliases: ['ha long'], center: [107.045, 20.95], zoom: 11 },
  { aliases: ['sa pa', 'sapa'], center: [103.843, 22.336], zoom: 12 },
  { aliases: ['ninh binh'], center: [105.974, 20.253], zoom: 11 },
  { aliases: ['can tho'], center: [105.785, 10.045], zoom: 12 },
  { aliases: ['phan thiet', 'mui ne'], center: [108.1, 10.93], zoom: 11 },
]

export function getDestinationView(destination: string): MapView | undefined {
  // Prefer the first destination for a multi-city trip. Parent can supply exact framing.
  const text = normalizeMapSearch(destination)
  const matches = views.flatMap((view) => view.aliases.flatMap((alias) => {
    const start = text.indexOf(alias)
    return start >= 0 && (start === 0 || /[^a-z]/.test(text[start - 1]))
      && (start + alias.length === text.length || /[^a-z]/.test(text[start + alias.length])) ? [{ view, start }] : []
  })).sort((a, b) => a.start - b.start)
  return matches[0]?.view
}

const AREA_ALIASES: Record<string, string[]> = {
  da_lat: ['da lat', 'dalat'], da_nang: ['da nang', 'danang'], ha_noi: ['ha noi', 'hanoi'],
  ho_chi_minh: ['ho chi minh', 'sai gon', 'saigon'], nha_trang: ['nha trang'], hoi_an: ['hoi an'],
  hue: ['hue'], phu_quoc: ['phu quoc'], vung_tau: ['vung tau'], ha_long: ['ha long'],
  sa_pa: ['sa pa', 'sapa'], ninh_binh: ['ninh binh'], can_tho: ['can tho'], phan_thiet: ['phan thiet', 'mui ne'],
}

export function getDestinationAreaIds(destination: string): string[] {
  const text = ` ${normalizeMapSearch(destination).replace(/_/g, ' ')} `
  return Object.entries(AREA_ALIASES).filter(([, aliases]) => aliases.some((alias) =>
    new RegExp(`\\b${alias}\\b`).test(text))).map(([id]) => id)
}
