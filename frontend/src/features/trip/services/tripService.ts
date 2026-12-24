import type { Trip } from '../types'
import { chatApi } from '../../chat/services/chatApi'
import { supabase } from '../../../lib/supabase'
import { workspaceRequest } from '../../itinerary/services/workspaceService'

export type StoredTrip = {
  trip_id: string; user_id?: string; title: string | null; destination: string | null
  start_date: string | null; end_date: string | null; cover_url: string | null
  suggested_cover_url?: string
  cover_attribution?: string | null
  budget: number | null; currency: string; travelers: string[]
}

export function toTrip(item: StoredTrip): Trip {
  const when = [item.start_date, item.end_date].filter(Boolean).join(' – ')
  return {
    id: item.trip_id, ownerId: item.user_id, name: item.title ?? 'Trip', destination: item.destination ?? '',
    startDate: item.start_date, endDate: item.end_date,
    when, duration: when, budget: item.budget == null ? '' : `${item.budget.toLocaleString()} ${item.currency}`,
    travelers: item.travelers ?? [], cover: item.cover_url ?? '', coverAttribution: item.cover_attribution ?? '', chats: [],
    suggestedCover: item.suggested_cover_url,
  }
}

export const tripService = {
  async list(userId?: string, signal?: AbortSignal): Promise<Trip[]> {
    const session = supabase ? await supabase.auth.getSession() : null
    if (!session?.data.session || (userId && session.data.session.user.id !== userId)) return []
    const stored: StoredTrip[] = []
    for (let offset = 0; ; offset += 100) {
      const page = await workspaceRequest<StoredTrip[]>(`/trips?saved_only=true&limit=100&offset=${offset}`, { signal })
      stored.push(...page)
      if (page.length < 100) break
    }
    return stored.map(toTrip)
  },
  async viewLink(id: string) {
    const { token } = await workspaceRequest<{ token: string }>(`/trips/${id}/links`, {
      method: 'POST', body: JSON.stringify({ kind: 'view' }),
    })
    return new URL(`/shared-trips/${token}`, window.location.origin).href
  },
  remove: (id: string) => workspaceRequest<void>('/trips/' + id, { method: 'DELETE' }),
  async get(id: string) { return toTrip(await workspaceRequest<StoredTrip>(`/trips/${id}`)) },
  async update(id: string, changes: Partial<Pick<Trip, 'name' | 'destination' | 'when' | 'budget' | 'travelers' | 'cover'>>) {
    const dates = changes.when?.match(/\d{4}-\d{2}-\d{2}/g) ?? []
    if (changes.budget && !/^\d+$/.test(changes.budget)) throw new Error('Enter a numeric budget.')
    if (changes.when && !dates.length) throw new Error('Select exact dates to update this trip.')
    return toTrip(await workspaceRequest<StoredTrip>(`/trips/${id}`, {
      method: 'PATCH', body: JSON.stringify({
        ...(changes.name === undefined ? {} : { title: changes.name }),
        ...(changes.cover === undefined ? {} : { cover_url: changes.cover || null }),
        ...(changes.destination === undefined ? {} : { destination: changes.destination || null }),
        ...(changes.when === undefined ? {} : { start_date: dates[0] ?? null, end_date: dates[1] ?? dates[0] ?? null }),
        ...(changes.budget === undefined ? {} : { budget: changes.budget === '' ? null : Number(changes.budget) }),
        ...(changes.travelers === undefined ? {} : { travelers: changes.travelers }),
      }),
    }))
  },
  async addChat(id: string, firstMessage = '') {
    await chatApi.create(id, firstMessage.trim() || 'New chat')
    return tripService.get(id)
  },
  async create(input: Pick<Trip, 'name' | 'destination' | 'when'> & { budget?: string; travelers?: number; prompt?: string }) {
    const dates = input.when.match(/\d{4}-\d{2}-\d{2}/g) ?? []
    const trip = toTrip(await workspaceRequest<StoredTrip>('/trips', {
      method: 'POST', body: JSON.stringify({
        title: input.name, destination: input.destination || null,
        start_date: dates[0] ?? null, end_date: dates[1] ?? dates[0] ?? null,
        travelers: Array.from({ length: input.travelers ?? 0 }, (_, index) => `T${index + 1}`),
      }),
    }))
    const notes = [input.prompt?.trim(), !dates.length ? input.when : '', input.budget && input.budget !== 'Any budget' ? `Budget: ${input.budget}` : ''].filter(Boolean)
    if (notes.length) await workspaceRequest(`/trips/${trip.id}/workspace`, {
      method: 'PATCH', body: JSON.stringify({ expected_revision: 0,
        notes: notes.map((text) => ({ id: crypto.randomUUID(), text })),
      }),
    })
    return trip
  },
}
