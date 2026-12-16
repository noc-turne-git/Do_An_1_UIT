import { useState } from 'react'
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { workspaceRequest } from '../../itinerary/services/workspaceService'

type Notice = { notification_id: string; trip_id: string; message: string; created_at: string; read_at: string | null; can_open?: boolean }
type Feed = { items: Notice[]; unread_count: number }

export function NotificationsPanel({ onExplore, onOpenTrip }: { onExplore: () => void; onOpenTrip: (id: string) => void }) {
  const [unread, setUnread] = useState(false)
  const userId = useAuthStore(state => state.user?.id)
  const client = useQueryClient()
  const key = ['notifications', userId]
  const feed = useInfiniteQuery({
    queryKey: [...key, unread],
    enabled: !!userId,
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => workspaceRequest<Feed>(
      '/notifications?unread=' + unread + '&offset=' + pageParam, { signal }),
    getNextPageParam: (last, _, offset) => last.items.length === 50 ? offset + 50 : undefined,
    refetchInterval: 30000,
  })
  const read = useMutation({
    mutationFn: (id: string) => workspaceRequest<void>('/notifications/' + id + '/read', { method: 'PATCH' }),
    onSuccess: () => client.invalidateQueries({ queryKey: key }),
  })
  const items = feed.data?.pages.flatMap(page => page.items) ?? []
  return <div className="flex h-full flex-col p-5">
    <header className="flex items-center justify-between border-b pb-4"><div className="flex items-center gap-2"><h2 className="text-lg font-semibold">Notifications</h2><span className="rounded-full bg-neutral-100 px-2 py-0.5 text-xs">{feed.data?.pages[0]?.unread_count ?? (userId ? '—' : 0)}</span></div><label className="flex items-center gap-2 text-xs text-neutral-500">Unread<input type="checkbox" checked={unread} onChange={(event) => setUnread(event.target.checked)} aria-label="Show unread notifications only" /></label></header>
    {(feed.isError || read.isError) && <p role="alert">Could not update notifications. Please try again.</p>}
    {feed.isLoading ? <p role="status">Loading notifications...</p> : items.length ? (
      <div className="overflow-y-auto">
        {items.map(item => (
          <div key={item.notification_id} className="border-b py-4">
            <button disabled={!!item.read_at || read.isPending}
              title={item.read_at ? 'Read' : 'Mark as read'}
              onClick={() => read.mutate(item.notification_id)}
              className="block w-full text-left text-sm">
              <span className={item.read_at ? 'text-neutral-500' : 'font-semibold'}>{item.message}</span>
              <time className="mt-1 block text-xs text-neutral-500">{new Date(item.created_at).toLocaleString()}</time>
            </button>
            {item.can_open && <button type="button" onClick={() => {
              if (!item.read_at) read.mutate(item.notification_id)
              onOpenTrip(item.trip_id)
            }} className="mt-2 text-xs font-medium underline underline-offset-2">Open trip</button>}
          </div>
        ))}
        {feed.hasNextPage && <button disabled={feed.isFetching} onClick={() => void feed.fetchNextPage()}>Load more</button>}
      </div>
    ) : feed.isError ? null : unread ? <p className="m-auto">No unread notifications.</p> : (
      <div className="flex flex-1 flex-col items-center justify-center text-center"><span className="mb-5 grid h-16 w-16 place-items-center rounded-full bg-neutral-900 text-3xl text-white">♧</span><h3 className="font-semibold">No notifications yet. Let’s fix that.</h3><p className="mt-2 max-w-xs text-sm leading-6 text-neutral-500">Invite someone to your trip to get updates here.</p><button onClick={onExplore} className="mt-5 rounded-xl bg-neutral-900 px-5 py-2.5 text-sm font-medium text-white">Get inspired</button></div>
    )}
  </div>
}
