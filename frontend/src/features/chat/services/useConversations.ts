import { useQuery } from '@tanstack/react-query'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { chatApi } from './chatApi'

export const conversationKeys = (userId: string) => ['chat', 'conversations', userId] as const

export function useConversations() {
  const userId = useAuthStore((state) => state.user?.id ?? 'anonymous')
  const ready = useAuthStore((state) => state.ready)
  return useQuery({
    queryKey: conversationKeys(userId),
    queryFn: chatApi.list,
    enabled: Boolean(ready),
    retry: false,
  })
}
