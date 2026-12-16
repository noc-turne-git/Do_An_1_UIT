import { useDeferredValue, useEffect, useRef, useState } from 'react'
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Check, Copy, Eye, Link2, Mail, MessageCircle, Search, Share2, Smartphone, UserPlus, UserRound, X } from 'lucide-react'
import { Button } from '../../../components/Button'
import { workspaceRequest } from '../../itinerary/services/workspaceService'

export type TripAction = 'invite' | 'share' | 'more'
type Props = { action: TripAction; tripId: string; tripName: string; userId: string; onClose: () => void }
type Candidate = { user_id: string; full_name: string; avatar_url: string | null }
const titles = { invite: 'Invite travelers', share: 'Share trip', more: 'More trip actions' }
const pageSize = 20

function InvitePeople({ path, userId }: { path: string; userId: string }) {
  const client = useQueryClient()
  const [search, setSearch] = useState('')
  const query = useDeferredValue(search.trim())
  const key = ['trip-invite-candidates', userId, path]
  const candidates = useInfiniteQuery({
    queryKey: [...key, query],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => workspaceRequest<Candidate[]>(path + '/invite-candidates?' +
      new URLSearchParams({ q: query, offset: String(pageParam), limit: String(pageSize) }), { signal }),
    getNextPageParam: (last, _, offset) => last.length === pageSize ? offset + pageSize : undefined,
  })
  const invite = useMutation({
    mutationFn: (person: Candidate) => workspaceRequest<void>(path + '/members', {
      method: 'POST', body: JSON.stringify({ user_id: person.user_id }),
    }),
    onSuccess: () => client.invalidateQueries({ queryKey: key }),
  })
  const people = candidates.data?.pages.flat() ?? []
  return <div className="space-y-2.5">
    <p className="text-sm text-slate-600">Inviting a traveler gives them edit access and sends an in-app notification.</p>
    <label className="flex items-center gap-2 rounded-xl border border-slate-200 px-3 text-slate-500 focus-within:border-slate-500">
      <Search size={16} aria-hidden="true"/>
      <input autoFocus aria-label="Search app users" maxLength={100} placeholder="Search app users by name"
        value={search} onChange={(event) => setSearch(event.target.value)}
        className="w-full py-2.5 text-sm text-slate-900 outline-none"/>
    </label>
    <div className="max-h-56 overflow-y-auto">
      {candidates.isPending && <p role="status" className="py-3 text-sm text-slate-500">Loading travelers…</p>}
      {candidates.isError && <p role="alert" className="py-3 text-sm text-red-700">Could not load travelers. <button type="button" className="underline" onClick={() => void candidates.refetch()}>Try again</button></p>}
      {candidates.isSuccess && people.length === 0 && <p className="py-3 text-sm text-slate-500">{query ? 'No matching travelers.' : 'No travelers available to invite.'}</p>}
      {people.length > 0 && <ul className="divide-y divide-slate-100">
        {people.map((person) => <li key={person.user_id} className="flex items-center gap-3 py-2">
          <span className="grid size-9 shrink-0 place-items-center overflow-hidden rounded-full bg-slate-100 text-slate-600">
            {person.avatar_url ? <img src={person.avatar_url} alt="" referrerPolicy="no-referrer" className="size-full object-cover"/> : <UserRound size={17}/>}
          </span>
          <span className="min-w-0 flex-1 truncate text-sm font-medium" title={person.full_name}>{person.full_name}</span>
          <Button type="button" aria-label={`Invite ${person.full_name}`} disabled={invite.isPending}
            onClick={() => invite.mutate(person)} className="!px-3 !py-1.5 !text-xs">
            <UserPlus size={14}/>{invite.isPending && invite.variables?.user_id === person.user_id ? 'Inviting…' : 'Invite'}
          </Button>
        </li>)}
      </ul>}
      {candidates.hasNextPage && <Button type="button" variant="quiet" disabled={candidates.isFetching}
        onClick={() => void candidates.fetchNextPage()}>Load more</Button>}
    </div>
    {invite.isSuccess && <p role="status" className="text-xs font-medium text-emerald-700">{invite.variables.full_name} was invited and can now edit this trip.</p>}
    {invite.isError && <p role="alert" className="text-xs text-red-700">Could not invite {invite.variables?.full_name}. Try again.</p>}
  </div>
}

function LinkControls({ link, label, pending }: { link?: string; label: string; pending: boolean }) {
  const input = useRef<HTMLInputElement>(null)
  const [status, setStatus] = useState('')
  return <>
    <div className="flex flex-wrap gap-2">
      <input ref={input} aria-label={label} readOnly value={link ?? ''}
        placeholder={pending ? 'Loading link…' : undefined} onFocus={(event) => event.currentTarget.select()}
        className="min-w-0 flex-1 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700"/>
      <Button type="button" variant="primary" disabled={!link}
        className="bg-blue-600! hover:bg-blue-700! focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600"
        onClick={async () => {
          if (!link) return
          try {
            await navigator.clipboard.writeText(link)
            setStatus('Copied')
          } catch {
            input.current?.focus()
            input.current?.select()
            setStatus('Link selected. Copy it from the field.')
          }
        }}>
        {status === 'Copied' ? <Check size={15}/> : <Copy size={15}/>}Copy link
      </Button>
    </div>
    {status && <p role="status" className="text-xs text-slate-600">{status}</p>}
  </>
}

function SharePlatforms({ link, tripName }: { link: string; tripName: string }) {
  const url = encodeURIComponent(link)
  const smsSeparator = /iPad|iPhone|iPod/.test(navigator.userAgent) ? '&' : '?'
  const [status, setStatus] = useState('')
  const platforms = [
    { name: 'Facebook', href: 'https://www.facebook.com/sharer/sharer.php?u=' + url, icon: Share2 },
    { name: 'Messenger', href: 'https://www.messenger.com/', icon: MessageCircle, paste: true },
    { name: 'Zalo', href: 'https://chat.zalo.me/', icon: MessageCircle, paste: true },
    { name: 'SMS', href: 'sms:' + smsSeparator + 'body=' + url, icon: Smartphone },
    { name: 'WhatsApp', href: 'https://wa.me/?text=' + url, icon: MessageCircle },
    { name: 'Email', href: 'mailto:?subject=' + encodeURIComponent(tripName) + '&body=' + url, icon: Mail },
  ]
  return <div className="space-y-2.5">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      {platforms.map(({ name, href, icon: Icon, paste }) => <a key={name} href={href}
        target={href.startsWith('https:') ? '_blank' : undefined} rel="noopener noreferrer"
        onClick={paste ? () => {
          setStatus(`Use Copy link, then paste it into your ${name} conversation.`)
          void navigator.clipboard?.writeText(link).then(
            () => setStatus(`Link copied. Paste it into your ${name} conversation.`),
            () => {},
          )
        } : undefined}
        className="flex items-center gap-2 rounded-xl border border-slate-200 px-3 py-2.5 text-sm font-medium hover:bg-slate-50">
        <Icon size={16} aria-hidden="true" className="shrink-0 text-slate-600"/>{name}
      </a>)}
    </div>
    {typeof navigator.share === 'function' && <Button type="button" variant="quiet" onClick={async () => {
      try {
        await navigator.share({ title: tripName, url: link })
      } catch (error) {
        if (!(error instanceof DOMException && error.name === 'AbortError')) setStatus('Could not open sharing options. You can copy the link.')
      }
    }}><Share2 size={15}/>More apps</Button>}
    {status && <p role="status" className="text-xs text-slate-600">{status}</p>}
  </div>
}

export function TripActions({ action, tripId, tripName, userId, onClose }: Props) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const path = '/trips/' + tripId
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    const trigger = document.activeElement
    element?.showModal()
    return () => {
      element?.close()
      if (trigger instanceof HTMLElement) trigger.focus()
    }
  }, [])
  const { mutate: loadLink, data: link, isError: linkError } = useMutation({
    mutationFn: async () => {
      const kind = action === 'invite' ? 'invite' : 'view'
      const { token } = await workspaceRequest<{ token: string }>(path + '/links', {
        method: 'POST', body: JSON.stringify({ kind }),
      })
      if (kind === 'invite') void client.invalidateQueries({ queryKey: ['notifications', userId] })
      const route = kind === 'invite' ? path + '#invite=' + token : '/shared-trips/' + token
      return new URL(route, window.location.origin).href
    },
  })
  const requestedLink = useRef<string | null>(null)
  useEffect(() => {
    const key = path + ':' + action
    if (action === 'more' || requestedLink.current === key) return
    requestedLink.current = key
    loadLink()
  }, [action, loadLink, path])
  const duplicate = useMutation({
    mutationFn: () => workspaceRequest<{ trip_id: string }>(path + '/duplicate', { method: 'POST' }),
    onSuccess: (copy) => {
      void client.invalidateQueries({ queryKey: ['trips'] })
      navigate('/trips/' + copy.trip_id)
    },
  })
  const inviting = action === 'invite'
  return <dialog ref={dialog} aria-label={titles[action]}
    onCancel={(event) => { event.preventDefault(); onClose() }}
    onClick={(event) => { if (event.target === event.currentTarget) onClose() }}
    className="fixed inset-0 m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-auto rounded-2xl bg-white p-0 text-slate-900 shadow-xl backdrop:bg-black/35">
    <section className="space-y-4 p-5 sm:p-6">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold">{titles[action]}</h2>
          <p className="mt-1 break-words text-sm text-slate-500">{tripName}</p>
        </div>
        <Button type="button" variant="quiet" aria-label="Close" onClick={onClose} className="!p-2"><X size={18}/></Button>
      </header>
      {inviting && <InvitePeople path={path} userId={userId}/>}
      {action !== 'more' && <section className="space-y-2.5 rounded-xl border border-slate-200 bg-slate-50 p-3.5">
        <h3 className="flex items-center gap-2 text-sm font-semibold">{inviting ? <Link2 size={16}/> : <Eye size={16}/>}
          {inviting ? 'Invitation link' : 'View-only link'}
        </h3>
        <p className="text-xs leading-relaxed text-slate-600">{inviting
          ? 'One person can use this link to join and edit the trip. Expires in 7 days.'
          : 'Anyone with the link can view the itinerary for 7 days.'}</p>
        <LinkControls link={link} label={inviting ? 'Invitation link' : 'Share link'} pending={!link && !linkError}/>
        {linkError && <p role="alert" className="text-xs text-red-700">
          Could not load the link. <button type="button" className="underline" onClick={() => loadLink()}>Try again</button>
        </p>}
      </section>}
      {action === 'share' && link && <SharePlatforms link={link} tripName={tripName}/>}
      {action === 'more' && <footer className="flex justify-end border-t border-slate-100 pt-3">
        <Button type="button" disabled={duplicate.isPending} onClick={() => duplicate.mutate()}>
          Duplicate trip
        </Button>
      </footer>}
      {duplicate.isError && <p role="alert" className="text-sm text-red-700">Could not duplicate the trip. Try again.</p>}
    </section>
  </dialog>
}

export function JoinTrip({ token }: { token: string }) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const join = useMutation({
    mutationFn: () => workspaceRequest<{ trip_id: string }>('/shared-trips/join', {
      method: 'POST', body: JSON.stringify({ token }),
    }),
    onSuccess: ({ trip_id }) => {
      void client.invalidateQueries({ queryKey: ['trips'] })
      navigate('/trips/' + trip_id, { replace: true })
    },
  })
  return <section className="space-y-4 p-8">
    <h1 className="text-xl font-semibold">Trip invitation</h1>
    <Button disabled={join.isPending} onClick={() => join.mutate()}>Join trip</Button>
    {join.isError && <p role="alert">Could not join. This link may be expired or already used.</p>}
  </section>
}
