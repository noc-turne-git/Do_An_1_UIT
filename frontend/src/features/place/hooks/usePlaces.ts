import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchPlaceIndex } from '../services/mapPlaceService'
import { hasCoordinates, normalizeMapSearch } from '../../map/model'
import { discoverPlaces, placeService, type DiscoveryLocation } from '../services/placeService'
import { catalogCategory, catalogToPlace } from '../services/catalogAdapters'
import { useAuthStore } from '../../auth/store/useAuthStore'

export function usePlaceAreas() {
  return useQuery({
    queryKey: ['place-areas'], queryFn: ({ signal }) => placeService.areas(signal),
    select: (ids) => ids.map((id) => ({ id, name: id.replaceAll('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase()) })),
    staleTime: 5 * 60 * 1000,
  })
}

export function useExplorePlaces(areaId: string) {
  const areaIds = areaId ? [areaId] : []
  return useQuery({
    queryKey: ['place-catalog', ...areaIds],
    queryFn: ({ signal }) => placeService.explore(areaIds, signal),
    select: (rows) => rows.map(catalogToPlace),
    enabled: areaIds.length > 0, staleTime: 5 * 60 * 1000, retry: false,
  })
}

export function usePlaceSearch() {
  const client = useQueryClient()
  return async (search: string, kind?: string) => {
    const rows = await client.fetchQuery({
      queryKey: ['place-search-index'],
      queryFn: ({ signal }) => fetchPlaceIndex(signal),
      staleTime: 5 * 60 * 1000,
    })
    let best
    let bestRank = Infinity
    for (const row of rows) {
      if (!row.area_id?.trim() || !hasCoordinates(row)) continue
      if (kind && catalogCategory(row) !== kind) continue
      const name = normalizeMapSearch(row.name)
      const rank = name === search ? 0 : name.startsWith(search) ? 1 : name.includes(search) ? 2
        : normalizeMapSearch(row.address ?? '').includes(search) ? 3 : Infinity
      if (rank < bestRank) {
        best = row
        bestRank = rank
        if (rank === 0) break
      }
    }
    return best
  }
}

export function useSavedPlaces() {
  const userId = useAuthStore((state) => state.user?.id)
  const ready = useAuthStore((state) => state.ready)
  const client = useQueryClient()
  const queryKey = ['places', 'saved', userId]
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => placeService.saved(userId!, signal),
    select: (rows) => rows.map((row) => ({ ...catalogToPlace(row), savedNote: row.note })),
    enabled: ready && Boolean(userId), retry: false,
  })
  const mutation = useMutation({
    mutationFn: ({ owner, id, saved }: { owner: string; id: string; saved: boolean }) =>
      placeService.setSaved(owner, id, saved),
    onSuccess: (_, { owner }) => client.invalidateQueries({ queryKey: ['places', 'saved', owner] }),
  })
  return {
    ...query, userId,
    saving: mutation.isPending && mutation.variables.owner === userId,
    saveFailed: mutation.isError && mutation.variables.owner === userId,
    setSaved(id: string, saved: boolean, onSuccess?: () => void) {
      if (!userId || !query.isSuccess || mutation.isPending) return
      mutation.mutate({ owner: userId, id, saved }, {
        onSuccess: () => { if (useAuthStore.getState().user?.id === userId) onSuccess?.() },
      })
    },
  }
}

export function useDiscoverPlaces(location?: DiscoveryLocation) {
  return useQuery({
    queryKey: ['places', 'discover', location],
    queryFn: ({ signal }) => discoverPlaces(location!, signal),
    enabled: Boolean(location),
    retry: false,
    staleTime: 5 * 60_000,
  })
}


export function useSavedPlaceCollection() {
  const saved = useSavedPlaces()
  const places = saved.data ?? []
  return {
    places,
    savedIds: places.map((place) => place.id),
    toggleSaved: (placeId: string) => saved.setSaved(placeId, !places.some((place) => place.id === placeId)),
    isLoading: saved.isLoading,
    isError: saved.isError,
  }
}
