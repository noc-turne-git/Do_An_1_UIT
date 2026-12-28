import { apiRequest, type ApiError } from '../../../services/api/client'

export interface CatalogMapRow {
  place_id: string
  name: string
  area_id: string | null
  category: string | null
  primary_taxonomy: string | null
  taxonomy_tags: string[] | null
  types: string[] | null
  latitude: number | null
  longitude: number | null
  routing_latitude?: number | null
  routing_longitude?: number | null
  routing_label?: string | null
  address: string | null
  rating: number | null
  user_rating_count: number | null
  photos: unknown
  opening_hours: unknown
  opening_hours_verified: boolean | null
  price: unknown
  source: string | null
}

// The map, search and place details read the Backend catalog, which is also the catalog used by the AI.
const PAGE_SIZE = 250

async function catalogRequest<T>(path: string, signal: AbortSignal): Promise<T> {
  try {
    return await apiRequest<T>(`/api/v1/places${path}`, { signal })
  } catch (cause) {
    throw Object.assign(new Error('Không đọc được địa điểm từ database. Kiểm tra backend và kết nối database.', { cause }),
      { status: (cause as ApiError)?.status })
  }
}

export async function fetchPlaceDetail(placeId: string, signal: AbortSignal) {
  try {
    return await catalogRequest<CatalogMapRow & { description: string | null }>(`/${encodeURIComponent(placeId)}`, signal)
  } catch (error) {
    if ((error as ApiError).status === 404) return null
    throw error
  }
}

type SearchRow = Pick<CatalogMapRow, 'place_id' | 'area_id' | 'name' | 'address' | 'latitude' | 'longitude'
  | 'primary_taxonomy' | 'category' | 'taxonomy_tags' | 'types'>

export function fetchPlaceIndex(signal: AbortSignal) {
  return catalogRequest<SearchRow[]>('/index', signal)
}

export async function fetchMapAreas(signal: AbortSignal): Promise<string[]> {
  const rows = await fetchPlaceIndex(signal)
  return [...new Set(rows.flatMap((row) => row.area_id?.trim() ? [row.area_id] : []))].sort()
}

export async function fetchMapPlaces(areaIds: readonly string[], signal: AbortSignal): Promise<CatalogMapRow[]> {
  const areas = await Promise.all([...new Set(areaIds)].map(async (areaId) => {
    const rows: CatalogMapRow[] = []
    for (let offset = 0; ; offset += PAGE_SIZE) {
      const params = new URLSearchParams({ area_id: areaId, limit: String(PAGE_SIZE), offset: String(offset) })
      const page = await catalogRequest<CatalogMapRow[]>(`?${params}`, signal)
      rows.push(...page)
      if (page.length < PAGE_SIZE) return rows
    }
  }))
  return areas.flat().sort((a, b) => a.place_id < b.place_id ? -1 : 1)
}
