import { requireSupabase } from '../../../lib/supabase'
import { apiRequest } from '../../../services/api/client'

export type Activity = {
  id: string
  day: number
  name: string
  start_time: string | null
  end_time: string | null
  place_id?: string | null
  category?: string | null
  image?: string | null
  price?: number | null
  catalog_price?: { min: number; max: number; currency: string; price_status: 'ESTIMATED' | 'VERIFIED_FREE' | 'ESTIMATED_FREE' } | null
  currency?: string
  favorite?: boolean
  comments?: { id: string; text: string }[]
}

export type TripIdea = Omit<Activity, 'day' | 'start_time' | 'end_time' | 'comments' | 'catalog_price'>
export type WorkspaceChanges = Partial<Pick<Workspace, 'activities' | 'ideas' | 'preferences' | 'notes'>>
export type SaveWorkspace = (changes: WorkspaceChanges, options?: { onSuccess: () => void }) => void

export type Workspace = {
  trip_id: string; revision: number; activities: Activity[]
  has_activity_overrides?: boolean
  ideas?: TripIdea[]
  notes?: { id: string; text: string }[]
  preferences?: { id: string; text: string; status: string }[]
}

export async function workspaceRequest<T>(path: string, init?: RequestInit) {
  const { data, error } = await requireSupabase().auth.getSession()
  if (error || !data.session) throw new Error('Please sign in to save your schedule.')
  return apiRequest<T>(`/api/v1${path}`, {
    ...init,
    headers: { ...init?.headers, Authorization: `Bearer ${data.session.access_token}` },
  })
}

export const loadWorkspace = (tripId: string, signal?: AbortSignal) =>
  workspaceRequest<Workspace>(`/trips/${tripId}/workspace`, { signal })

export const saveActivities = (tripId: string, revision: number, activities: Activity[]) =>
  workspaceRequest<Workspace>(`/trips/${tripId}/workspace`, {
    method: 'PATCH', body: JSON.stringify({ expected_revision: revision, activities }),
  })

export async function addTripIdea(tripId: string, place: { id: string; name: string }) {
  const { revision, ideas } = await loadWorkspace(tripId)
  if (!ideas) throw new Error('Could not load trip ideas.')
  if (ideas.some((idea) => idea.place_id === place.id)) return
  return workspaceRequest<Workspace>(`/trips/${tripId}/workspace`, {
    method: 'PATCH', body: JSON.stringify({
      expected_revision: revision,
      ideas: [...ideas, { id: crypto.randomUUID(), place_id: place.id, name: place.name }],
    }),
  })
}
