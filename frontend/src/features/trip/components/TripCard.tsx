import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from 'react-router-dom'
import {
  ImagePlus,
  MapPin,
  MoreHorizontal,
  Pencil,
  Share2,
  Trash2,
} from 'lucide-react'

import { Modal } from '../../../components/Modal'
import type { Trip } from '../types'
import { useAuthStore } from '../../auth/store/useAuthStore'
import { useDeleteTrip, useUpdateTrip } from '../hooks/useTrips'
import { tripService } from '../services/tripService'
import { CardCover } from './CardCover'

export function TripCard({ trip }: { trip: Trip }) {
  const userId = useAuthStore(state => state.user?.id)
  const canManage = !!userId && trip.ownerId === userId
  const remove = useDeleteTrip()
  const update = useUpdateTrip()
  const [menu, setMenu] = useState(false)
  const [renameDraft, setRenameDraft] = useState<string | null>(null)
  const newName = renameDraft?.trim() ?? ''
  const canSaveName = Boolean(newName && newName !== trip.name && [...newName].length <= 250)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const handleShare = async () => {
    setMenu(false)

    try {
      const url = await tripService.viewLink(trip.id)
      if (navigator.share) {
        await navigator.share({ title: trip.name, text: `Check out my trip to ${trip.destination}`, url })
      } else {
        await navigator.clipboard.writeText(url)
        alert('View-only link copied. It expires in 7 days.')
      }
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'AbortError')) alert('Could not share this trip.')
    }
  }

  const handleChangePhoto = () => {
    setMenu(false)
    fileInputRef.current?.click()
  }

  const handleRename = () => {
    setMenu(false)
    update.reset()
    setRenameDraft(trip.name)
  }

  const closeRename = () => {
    if (!update.isPending) setRenameDraft(null)
  }

  const handlePhotoSelected = (
    event: React.ChangeEvent<HTMLInputElement>,
  ) => {
    const file = event.target.files?.[0]

    if (!file) return

    event.target.value = ''
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 256 * 1024) {
      alert('Choose a PNG, JPEG or WebP photo up to 256 KB.')
      return
    }
    const reader = new FileReader()
    reader.onerror = () => alert('Could not read this photo.')
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        update.mutate({ id: trip.id, changes: { cover: reader.result } }, {
          onError: () => alert('Could not save the cover photo.'),
        })
      }
    }
    reader.readAsDataURL(file)
  }

  const handleDelete = () => {
    setMenu(false)

    const confirmed = window.confirm(
      `Delete "${trip.name}"?\n\nThis action cannot be undone.`,
    )

    if (!confirmed) return

    remove.mutate(trip.id, { onError: () => alert('Could not delete this trip.') })
  }

  return (
    <article className="group relative aspect-[1.2] overflow-hidden rounded-2xl bg-neutral-200">
      {/* Cover */}
      <Link
        to={`/trips/${trip.id}`}
        className="absolute inset-0"
        aria-label={`Open ${trip.name}`}
      >
        <CardCover trip={trip}
          className="h-full w-full object-cover transition duration-500 group-hover:scale-[1.025]"
          fallback={<div className="grid h-full w-full place-items-center bg-emerald-800 text-emerald-100">
            <MapPin size={42} aria-hidden="true" />
          </div>} />

        <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-black/10 to-black/15" />
      </Link>

      {/* Options */}
      <button
        type="button"
        onClick={() => setMenu((value) => !value)}
        aria-label="Trip options"
        disabled={!canManage || remove.isPending || update.isPending}
        aria-expanded={menu}
        className={`
          absolute right-3 top-3 z-20
          grid h-9 w-9 place-items-center
          rounded-full
          bg-white/95
          text-neutral-800
          shadow-sm
          backdrop-blur
          transition-all duration-200
          hover:bg-white
          hover:shadow-md
          active:scale-95
          ${menu
            ? 'opacity-100'
            : 'opacity-0 group-hover:opacity-100 focus:opacity-100'}
        `}
      >
        <MoreHorizontal className="h-5 w-5" />
      </button>

      {/* Menu */}
      {menu && (
        <>
          {/* Invisible backdrop */}
          <button
            type="button"
            aria-label="Close menu"
            className="fixed inset-0 z-10 cursor-default"
            onClick={() => setMenu(false)}
          />

          <div
            className="
              absolute right-3 top-14 z-30
              w-48
              max-h-[calc(100%-3.75rem)] overflow-y-auto
              rounded-2xl
              border border-neutral-200
              bg-white
              p-1.5
              shadow-[0_16px_40px_rgba(0,0,0,0.16)]
            "
          >
           {/* Share */}
            <button
              type="button"
              onClick={handleShare}
              className="
                flex w-full items-center gap-3
                rounded-xl
                px-3 py-2.5
                text-left text-sm
                font-medium text-neutral-700
                transition-colors
                hover:bg-neutral-100
                hover:text-neutral-950
              "
            >
              <Share2 className="h-4 w-4 shrink-0" />
              <span>Share trip</span>
            </button>

            <button
              type="button"
              onClick={handleRename}
              className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm font-medium text-neutral-700 transition-colors hover:bg-neutral-100 hover:text-neutral-950"
            >
              <Pencil className="h-4 w-4 shrink-0" />
              <span>Rename trip</span>
            </button>

            {/* Change photo */}
            <button
              type="button"
              onClick={handleChangePhoto}
              className="
                flex w-full items-center gap-3
                rounded-xl
                px-3 py-2.5
                text-left text-sm
                font-medium text-neutral-700
                transition-colors
                hover:bg-neutral-100
                hover:text-neutral-950
              "
            >
              <ImagePlus className="h-4 w-4 shrink-0" />
              <span>Change photo</span>
            </button>

            <div className="my-1.5 h-px bg-neutral-100" />

            {/* Delete */}
            <button
              type="button"
              onClick={handleDelete}
              className="
                flex w-full items-center gap-3
                rounded-xl
                px-3 py-2.5
                text-left text-sm
                font-medium text-red-600
                transition-colors
                hover:bg-red-50
              "
            >
              <Trash2 className="h-4 w-4 shrink-0" />
              <span>Delete trip</span>
            </button>
          </div>
        </>
      )}

      {canManage && renameDraft !== null && createPortal(
        <Modal open onClose={closeRename} className="max-w-sm!">
          <form
            role="dialog"
            aria-modal="true"
            aria-label="Rename trip"
            className="space-y-4"
            onKeyDown={(event) => {
              if (event.key === 'Escape') closeRename()
            }}
            onSubmit={(event) => {
              event.preventDefault()
              if (!canSaveName || update.isPending) return
              update.mutate({ id: trip.id, changes: { name: newName } }, {
                onSuccess: () => setRenameDraft(null),
              })
            }}
          >
            <h2 className="text-lg font-semibold">Rename trip</h2>
            <input
              aria-label="Trip name"
              autoFocus
              required
              value={renameDraft}
              disabled={update.isPending}
              onChange={(event) => setRenameDraft(event.target.value)}
              className="w-full rounded-xl border border-neutral-300 px-3 py-2 outline-none focus:border-neutral-900"
            />
            {[...newName].length > 250 && <p className="text-sm text-red-600">Use 250 characters or fewer.</p>}
            {update.isError && <p role="alert" className="text-sm text-red-600">Could not rename this trip. Try again.</p>}
            <div className="flex justify-end gap-2">
              <button type="button" onClick={closeRename} disabled={update.isPending}
                className="rounded-full border px-4 py-2 text-sm font-medium">Cancel</button>
              <button type="submit" disabled={!canSaveName || update.isPending}
                className="rounded-full bg-neutral-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
                {update.isPending ? 'Saving…' : 'Save'}
              </button>
            </div>
          </form>
        </Modal>,
        document.body,
      )}

      {/* Hidden file picker */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={handlePhotoSelected}
      />

      {/* Trip information */}
      <Link
        to={`/trips/${trip.id}`}
        className="
          absolute inset-x-0 bottom-0
          flex items-end justify-between
          gap-3
          p-4
          text-white
        "
      >
        <span className="min-w-0">
          <strong className="block truncate text-lg font-bold">
            {trip.name}
          </strong>

          <span className="block truncate text-sm text-white/90">
            {trip.destination}
          </span>

          <span className="mt-1 block text-xs text-white/75">
            {trip.duration}
          </span>

          {trip.coverAttribution && (
            <span className="mt-1 block truncate text-[9px] text-white/70" title={trip.coverAttribution}>
              {trip.coverAttribution}
            </span>
          )}
        </span>

        {/* Travelers */}
        <span className="flex shrink-0 -space-x-2">
          {trip.travelers.slice(0, 3).map((person) => (
            <i
              key={person}
              className="
                grid h-8 w-8 place-items-center
                rounded-full
                border-2 border-white
                bg-neutral-700
                text-[10px]
                not-italic
              "
            >
              {person}
            </i>
          ))}

          {trip.travelers.length > 3 && (
            <i
              className="
                grid h-8 w-8 place-items-center
                rounded-full
                border-2 border-white
                bg-neutral-900
                text-xs
                not-italic
              "
            >
              +{trip.travelers.length - 3}
            </i>
          )}
        </span>
      </Link>
    </article>
  )
}
