import type { MapPlace } from '../map/types'

export type Place = {
  id: string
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
