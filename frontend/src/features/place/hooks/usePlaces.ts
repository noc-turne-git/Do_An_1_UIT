import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { discoverPlaces, placeService, type DiscoveryLocation } from '../services/placeService'
import { usePlaceCollection } from '../store/usePlaceCollection'
export function useExplorePlaces() { return useQuery({ queryKey: ['places', 'explore'], queryFn: placeService.explore }) }
export function useSavedPlaces() { return useQuery({ queryKey: ['places', 'saved'], queryFn: placeService.saved }) }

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
  const explore = useExplorePlaces()
  const savedIds = usePlaceCollection((state) => state.savedIds)
  const toggleSaved = usePlaceCollection((state) => state.toggleSaved)
  const places = useMemo(() => Array.from(new Map([
    ...(saved.data ?? []), ...(explore.data ?? []),
  ].map((place) => [place.id, place])).values()).filter((place) => savedIds.includes(place.id)),
  [saved.data, explore.data, savedIds])
  return { places, savedIds, toggleSaved, isLoading: saved.isLoading || explore.isLoading,
    isError: saved.isError || explore.isError }
}
