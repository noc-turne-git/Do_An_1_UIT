import type { MapPlace } from '../map/types'

export type Place = {
  savedNote?: string | null
  id: string
  areaId?: string | null
  name: string
  category: string
  location: string
  rating: string
  image: string
  mentions?: string
  latitude?: number | null
  longitude?: number | null
  mapPlace?: MapPlace
}
