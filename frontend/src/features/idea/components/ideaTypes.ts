import type { SaveWorkspace, TripIdea, Workspace } from '../../itinerary/services/workspaceService'

export type Idea = TripIdea

export type IdeaDialog = 'add' | 'edit' | 'details' | 'itinerary' | null

export type IdeaAction = 'itinerary' | 'edit' | 'details' | 'delete'

export type IdeaBoardProps = {
  workspace: Workspace
  duration?: number
  saving: boolean
  save: SaveWorkspace
}
