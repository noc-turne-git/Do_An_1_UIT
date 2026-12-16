import type { MapDay, MapPlace } from '../../map/types'
import { hasCoordinates } from '../../map/model'
export { catalogPrice, catalogHours, catalogToMapPlace } from '../../place/services/catalogAdapters'

/** UI fixture only: uses real IDs/coordinates without changing or saving a plan. */
export function sampleDaysForCatalog(places: readonly MapPlace[]): MapDay[] {
  const valid = places.filter(hasCoordinates)
  if (!valid.length) return []
  // Catalog IDs are grouped by type. Alternate types to exercise the marker styles.
  const groups = new Map<MapPlace['category'], string[]>()
  for (const place of valid) {
    if (!groups.has(place.category)) groups.set(place.category, [])
    groups.get(place.category)!.push(place.id)
  }
  const ids: string[] = []
  for (let i = 0; i < 8; i++) {
    for (const group of groups.values()) if (group[i]) ids.push(group[i])
  }
  const first = ids.slice(0, 4)
  const second = ids.slice(4, 8)
  return [{ id: 'sample-1', label: 'Ngày 1 · Mẫu', placeIds: first },
    ...(second.length ? [{ id: 'sample-2', label: 'Ngày 2 · Mẫu', placeIds: [first[0], ...second] }] : [])]
}
