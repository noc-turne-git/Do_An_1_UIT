import { fetchMapAreas, fetchMapPlaces, type CatalogMapRow } from './mapPlaceService'
import { apiRequest, type ApiError } from '../../../services/api/client'
import { requireSupabase } from '../../../lib/supabase'
export type DiscoveryLocation = { city: string } | { latitude: number; longitude: number }

export type DiscoveryPlace = {
  id: string
  name: string
  category: string
  city: string
  address: string | null
  rating: number | null
  latitude: number
  longitude: number
  distance_km: number | null
  photos?: unknown
}

export type DiscoveryResult = { city: string | null; places: DiscoveryPlace[] }

export function discoverPlaces(location: DiscoveryLocation, signal: AbortSignal) {
  const params = new URLSearchParams('city' in location
    ? { city: location.city }
    : { latitude: String(location.latitude), longitude: String(location.longitude) })
  return apiRequest<DiscoveryResult>(`/api/v1/places/discover?${params}`, { signal })
}

export async function fetchCatalogPlaceDetail(placeId: string, signal: AbortSignal) {
  try {
    return await apiRequest<CatalogMapRow & { description: string | null }>(`/api/v1/places/${encodeURIComponent(placeId)}`, { signal })
  } catch (error) {
    if ((error as ApiError).status === 404) return null
    throw error
  }
}

async function savedRequest<T>(userId: string, suffix: string, init: RequestInit) {
  const { data, error } = await requireSupabase().auth.getSession()
  if (error || !data.session || data.session.user.id !== userId) throw new Error('Please sign in again.')
  return apiRequest<T>(`/api/v1/saved-places${suffix}`, {
    ...init, headers: { Authorization: `Bearer ${data.session.access_token}` },
  })
}

type SavedCatalogRow = CatalogMapRow & { note?: string | null }

export const placeService = {
  areas: fetchMapAreas,
  explore: fetchMapPlaces,
  async saved(userId: string, signal: AbortSignal) {
    const rows: SavedCatalogRow[] = []
    for (let offset = 0; ; offset += 250) {
      const page = await savedRequest<SavedCatalogRow[]>(userId, `?limit=250&offset=${offset}`, { signal })
      rows.push(...page)
      if (page.length < 250) return rows
    }
  },
  setSaved(userId: string, placeId: string, saved: boolean) {
    return savedRequest<void>(userId, `/${encodeURIComponent(placeId)}`, { method: saved ? 'PUT' : 'DELETE' })
  },
}
