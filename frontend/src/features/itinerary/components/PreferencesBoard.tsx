import { useState } from 'react'
import { Check, Plus, X } from 'lucide-react'

import type { SaveWorkspace, Workspace } from '../services/workspaceService'

type Props = { items: NonNullable<Workspace['preferences']>; saving: boolean; save: SaveWorkspace; showHeading?: boolean }

export function PreferencesBoardRefactored({ items, saving, save, showHeading = true }: Props) {
  const suggestions = items.filter((item) => item.status === 'suggested')
  const preferences = items.filter((item) => item.status === 'accepted')
  const [draft, setDraft] = useState('')

  const add = () => {
    const text = draft.trim()
    if (!text || saving || preferences.some((p) => p.text === text)) return
    save({ preferences: [...items, { id: crypto.randomUUID(), text, status: 'accepted' }] },
      { onSuccess: () => setDraft('') })
  }

  function decide(id: string, status: 'accepted' | 'dismissed') {
    save({ preferences: items.map((p) => p.id === id ? { ...p, status } : p) })
  }

  return (
    <section className="w-full max-w-3xl">
      {/* Header */}
      {showHeading && <div className="mb-8">
        <h2 className="text-2xl font-semibold tracking-tight text-neutral-950">
          Trip preferences
        </h2>

        <p className="mt-2 max-w-xl text-sm leading-6 text-neutral-500">
          Tell your travel assistant what matters to you.
          These preferences will help personalize your trip.
        </p>
      </div>}

      {/* Suggested preferences */}
      {suggestions.length > 0 && (
        <div className="mb-8">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-neutral-400">
              Suggested for this trip
            </h3>

            <span className="text-xs text-neutral-400">
              Based on your trip
            </span>
          </div>

          <div className="space-y-2">
            {suggestions.map((item) => (
              <div
                key={item.id}
                className="group flex items-center gap-3 rounded-2xl border border-neutral-200 bg-white px-4 py-3.5 shadow-sm transition hover:border-neutral-300 hover:shadow-md"
              >
                {/* Icon */}
                <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-amber-50 text-amber-600">
                  <span className="text-sm">✦</span>
                </div>

                {/* Text */}
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-neutral-800">
                    {item.text}
                  </p>

                  <p className="mt-0.5 text-xs text-neutral-400">
                    Suggested based on your trip
                  </p>
                </div>

                {/* Accept */}
                <button
                  type="button" disabled={saving}
                  onClick={() => decide(item.id, 'accepted')}
                  className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-neutral-950 px-4 py-2 text-xs font-medium text-white transition hover:bg-neutral-800"
                >
                  <Check size={14} />
                  Accept
                </button>

                {/* Dismiss */}
                <button
                  type="button" disabled={saving}
                  aria-label={`Dismiss preference: ${item.text}`}
                  onClick={() => decide(item.id, 'dismissed')}
                  className="grid h-8 w-8 shrink-0 place-items-center rounded-full text-neutral-400 transition hover:bg-neutral-100 hover:text-neutral-700"
                >
                  <X size={15} />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Your preferences */}
      <div>
        <div className="mb-3">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-neutral-400">
            Your preferences
          </h3>
        </div>

        {/* Add preference */}


        <form
          onSubmit={(event) => {
            event.preventDefault()
            add()
          }}
          className="mb-5 flex items-center gap-2 rounded-2xl border border-neutral-200 bg-white px-2 py-2 shadow-sm transition focus-within:border-neutral-300 focus-within:ring-2 focus-within:ring-neutral-100"
        >
          <input
            aria-label="Trip preference" maxLength={5000} value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="e.g. We prefer hotels with free breakfast"
            className="min-w-0 flex-1 bg-transparent px-3 py-2 text-sm text-neutral-900 outline-none placeholder:text-neutral-400"
          />

          <button
            type="submit"
            aria-label="Add trip preference"
            disabled={saving || !draft.trim()}
            className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-neutral-200 bg-white text-neutral-700 shadow-sm transition hover:border-neutral-300 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-30"
          >
            <Plus size={17} strokeWidth={2} />
          </button>
        </form>

        {/* Preference chips */}
        {preferences.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {preferences.map((item) => (
              <div
                key={item.id}
                className="group inline-flex items-center gap-2 rounded-full border border-neutral-200 bg-neutral-50 py-2 pl-4 pr-2 text-sm text-neutral-700 transition hover:border-neutral-300 hover:bg-neutral-100"
              >
                <span>{item.text}</span>

                <button
                  type="button" disabled={saving}
                  aria-label={`Remove ${item.text}`}
                  onClick={() => save({ preferences: items.filter((p) => p.id !== item.id) })}
                  className="grid h-6 w-6 place-items-center rounded-full text-neutral-400 transition hover:bg-white hover:text-neutral-700"
                >
                  <X size={14} />
                </button>
              </div>
            ))}
          </div>
        ) : (
          <div className="rounded-2xl border border-dashed border-neutral-200 px-6 py-8 text-center">
            <p className="text-sm text-neutral-400">
              No preferences added yet.
            </p>

            <p className="mt-1 text-xs text-neutral-400">
              Add something to help personalize your trip.
            </p>
          </div>
        )}
      </div>
    </section>
  )
}
