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

// Use the running backend's catalog: Docker in dev:all, Supabase in dev:remote.
// Authentication still uses Supabase, but catalog reads must follow DATABASE_URL.
const PAGE_SIZE = 250

async function catalogRequest<T>(path: string, signal: AbortSignal): Promise<T> {
  try {
    return await apiRequest<T>(`/api/v1${path}`, { signal })
  } catch (cause) {
    throw Object.assign(new Error('Không đọc được địa điểm từ database. Kiểm tra backend và kết nối database.', { cause }),
      { status: (cause as ApiError)?.status })
  }
}

export async function fetchPlaceDetail(placeId: string, signal: AbortSignal) {
  try {
    return await catalogRequest<CatalogMapRow & { description: string | null }>(`/places/${encodeURIComponent(placeId)}`, signal)
  } catch (error) {
    if ((error as ApiError).status === 404) return null
    throw error
  }
}

type AreaRow = Pick<CatalogMapRow, 'place_id' | 'area_id'>
type SearchRow = AreaRow & Pick<CatalogMapRow, 'name' | 'address' | 'latitude' | 'longitude'
  | 'primary_taxonomy' | 'category' | 'taxonomy_tags' | 'types'>

async function fetchDirectory<T extends AreaRow>(projection: 'areas' | 'index' | 'map', signal: AbortSignal,
  areaIds: readonly string[] = []): Promise<T[]> {
  const rows: T[] = []
  for (let offset = 0; ; offset += PAGE_SIZE) {
    const params = new URLSearchParams({ projection, limit: String(PAGE_SIZE), offset: String(offset) })
    for (const id of areaIds) params.append('area_id', id)
    const data = await catalogRequest<T[]>(`/place-catalog?${params}`, signal)
    rows.push(...data)
    if (data.length < PAGE_SIZE) return rows
  }
}

export async function fetchMapAreas(signal: AbortSignal): Promise<string[]> {
  const rows = await fetchDirectory<AreaRow>('areas', signal)
  return [...new Set(rows.flatMap((row) => row.area_id?.trim() ? [row.area_id] : []))].sort()
}

export function fetchPlaceIndex(signal: AbortSignal) {
  return fetchDirectory<SearchRow>('index', signal)
}

export async function fetchMapPlaces(areaIds: readonly string[], signal: AbortSignal): Promise<CatalogMapRow[]> {
  if (!areaIds.length) return []
  return fetchDirectory<CatalogMapRow>('map', signal, areaIds)
}
