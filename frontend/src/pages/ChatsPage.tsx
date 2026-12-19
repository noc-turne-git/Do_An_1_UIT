import { ChatsHome } from '../features/chat'
import { useLocation, useSearchParams } from 'react-router-dom'

export function ChatsPage() {
  const [params] = useSearchParams()
  const location = useLocation()
  return <ChatsHome key={params.get('conversation_id') ?? params.get('chatTrip') ?? location.key} />
}
