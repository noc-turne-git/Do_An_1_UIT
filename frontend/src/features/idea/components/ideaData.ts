import { CalendarPlus, MapPin, Pencil, Trash2 } from 'lucide-react'

export const IDEA_ACTIONS = [
  { id: 'itinerary', label: 'Add to itinerary', icon: CalendarPlus },
  { id: 'edit', label: 'Edit details', icon: Pencil },
  { id: 'details', label: 'View details', icon: MapPin },
  { id: 'delete', label: 'Delete', icon: Trash2 },
] as const

export const getIdeaTag = (type: string) => type.split(' & ')[0]
