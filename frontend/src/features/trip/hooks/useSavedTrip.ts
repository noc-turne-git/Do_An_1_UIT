import { useQuery } from '@tanstack/react-query'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { getSavedTrip } from '../../itinerary/services/itineraryService'

export function useSavedTrip(tripId?: string) {
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  return useQuery({
    queryKey: ['saved-trip', tripId, userId],
    queryFn: ({ signal }) => getSavedTrip(tripId!, userId!, signal),
    enabled: Boolean(ready && userId && tripId),
    retry: false,
  })
}
