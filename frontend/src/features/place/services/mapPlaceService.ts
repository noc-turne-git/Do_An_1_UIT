import { requireSupabase } from '../../../lib/supabase'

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

// public.places already has shared_read for anon/authenticated (canonical_baseline.sql).
// Read only. Never request embedding, credentials, a service-role key or DB writes.
export const MAP_PLACE_COLUMNS = 'place_id,name,area_id,category,primary_taxonomy,taxonomy_tags,types,latitude,longitude,address,rating,user_rating_count,photos,opening_hours,opening_hours_verified,price,source'
const PAGE_SIZE = 250

export async function fetchPlaceDetail(placeId: string, signal: AbortSignal) {
  const { data, error } = await requireSupabase().from('places')
    .select(`${MAP_PLACE_COLUMNS},description`).eq('place_id', placeId)
    .abortSignal(signal).maybeSingle<CatalogMapRow & { description: string | null }>()
  if (error) throw new Error('Could not load place details. Please try again.')
  return data
}

type AreaRow = Pick<CatalogMapRow, 'place_id' | 'area_id'>
type SearchRow = AreaRow & Pick<CatalogMapRow, 'name' | 'address' | 'latitude' | 'longitude'
  | 'primary_taxonomy' | 'category' | 'taxonomy_tags' | 'types'>

async function fetchDirectory<T extends AreaRow>(columns: string, signal: AbortSignal): Promise<T[]> {
  const client = requireSupabase()
  const rows: T[] = []
  for (let offset = 0; ; offset += PAGE_SIZE) {
    const { data, error } = await client.from('places').select(columns)
      .or('business_status.is.null,business_status.neq.CLOSED_PERMANENTLY')
      .or('source.is.null,source.neq.mock')
      .order('place_id').range(offset, offset + PAGE_SIZE - 1).abortSignal(signal)
      .returns<T[]>()
    if (error) throw new Error('Không đọc được khu vực từ database. Kiểm tra kết nối và cấu hình Supabase.')
    rows.push(...(data ?? []))
    if (!data || data.length < PAGE_SIZE) return rows
  }
}

export async function fetchMapAreas(signal: AbortSignal): Promise<string[]> {
  const rows = await fetchDirectory<AreaRow>('place_id,area_id', signal)
  return [...new Set(rows.flatMap((row) => row.area_id?.trim() ? [row.area_id] : []))].sort()
}

export function fetchPlaceIndex(signal: AbortSignal) {
  return fetchDirectory<SearchRow>('place_id,area_id,name,address,latitude,longitude,primary_taxonomy,category,taxonomy_tags,types', signal)
}

export async function fetchMapPlaces(areaIds: readonly string[], signal: AbortSignal): Promise<CatalogMapRow[]> {
  if (!areaIds.length) return []
  const client = requireSupabase()
  const rows: CatalogMapRow[] = []
  for (let offset = 0; ; offset += PAGE_SIZE) {
    const { data, error } = await client.from('places').select(MAP_PLACE_COLUMNS)
      .in('area_id', [...areaIds])
      .or('business_status.is.null,business_status.neq.CLOSED_PERMANENTLY')
      .or('source.is.null,source.neq.mock')
      .order('place_id').range(offset, offset + PAGE_SIZE - 1).abortSignal(signal).returns<CatalogMapRow[]>()
    if (error) {
      if (error.code === '42703' || error.code === 'PGRST204') throw new Error('Schema database hiện tại chưa khớp catalog địa điểm (thiếu cột cần thiết). Kiểm tra project Supabase đang kết nối; bản đồ không tự chạy migration.')
      if (error.code === '42501') throw new Error('Database chưa cho phép tài khoản hiện tại đọc catalog địa điểm.')
      throw new Error('Không đọc được địa điểm từ database. Kiểm tra kết nối và cấu hình Supabase.')
    }
    rows.push(...(data ?? []))
    if (!data || data.length < PAGE_SIZE) return rows
  }
}
