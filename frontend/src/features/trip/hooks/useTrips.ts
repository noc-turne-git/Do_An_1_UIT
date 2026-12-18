import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { tripService } from '../services/tripService'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { listSavedTrips } from '../../itinerary/services/itineraryService'
import type { Trip } from '../types'

export const tripKeys = { all: ['trips'] as const, detail: (id: string) => ['trips', id] as const }
export function useTrips() {
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  return useQuery({
    queryKey: ['trips', 'saved', userId],
    queryFn: async ({ signal }): Promise<Trip[]> => {
      if (!userId) return []
      const trips = await listSavedTrips(userId, signal)
      return trips.map((trip) => {
        const title = trip.title ?? 'Trip'
        const dates = [trip.start_date, trip.end_date].filter(Boolean).join(' – ')
        return {
          id: trip.trip_id, name: title, destination: title, duration: dates, when: dates,
          budget: '', cover: '', travelers: [], chats: [],
        }
      })
    },
    enabled: ready,
    retry: false,
  })
}
export function useTrip(id: string) { return useQuery({ queryKey: tripKeys.detail(id), queryFn: () => tripService.get(id) }) }
export function useUpdateTrip() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: Parameters<typeof tripService.update>[1] }) => tripService.update(id, changes),
    onSuccess: (trip) => {
      client.setQueryData(tripKeys.detail(trip.id), trip)
      client.setQueryData(tripKeys.all, (old: Awaited<ReturnType<typeof tripService.list>> | undefined) => old?.map((item) => item.id === trip.id ? trip : item))
    },
  })
}
export function useAddTripChat() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ tripId, firstMessage }: { tripId: string; firstMessage?: string }) => tripService.addChat(tripId, firstMessage),
    onSuccess: (trip) => {
      client.setQueryData(tripKeys.detail(trip.id), trip)
      client.setQueryData(tripKeys.all, (old: Awaited<ReturnType<typeof tripService.list>> | undefined) => old?.map((item) => item.id === trip.id ? trip : item))
    },
  })
}
