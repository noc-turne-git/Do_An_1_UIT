import { fetchMapAreas, fetchMapPlaces, type CatalogMapRow } from './mapPlaceService'
import { apiRequest } from '../../../services/api/client'
import { requireSupabase } from '../../../lib/supabase'

async function savedRequest<T>(userId: string, suffix: string, init: RequestInit) {
  const { data, error } = await requireSupabase().auth.getSession()
  if (error || !data.session || data.session.user.id !== userId) throw new Error('Please sign in again.')
  return apiRequest<T>(`/api/v1/saved-places${suffix}`, {
    ...init, headers: { Authorization: `Bearer ${data.session.access_token}` },
  })
}

export const placeService = {
  areas: fetchMapAreas,
  explore: fetchMapPlaces,
  async saved(userId: string, signal: AbortSignal) {
    const rows: CatalogMapRow[] = []
    for (let offset = 0; ; offset += 250) {
      const page = await savedRequest<CatalogMapRow[]>(userId, `?limit=250&offset=${offset}`, { signal })
      rows.push(...page)
      if (page.length < 250) return rows
    }
  },
  setSaved(userId: string, placeId: string, saved: boolean) {
    return savedRequest<void>(userId, `/${encodeURIComponent(placeId)}`, { method: saved ? 'PUT' : 'DELETE' })
  },
}
