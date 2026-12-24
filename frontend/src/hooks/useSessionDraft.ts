import { useState, type Dispatch, type SetStateAction } from 'react'

export const sessionDraftKey = (userId: string, ...parts: string[]) =>
  `travelio.draft:${JSON.stringify([userId, ...parts])}`

export function readSessionDraft<T>(key: string | undefined, initial: T): T {
  if (!key) return initial
  try {
    const saved = sessionStorage.getItem(key)
    if (saved === null) return initial
    const value = JSON.parse(saved)?.value
    if (value === undefined || (initial !== null && (typeof value !== typeof initial || Array.isArray(value) !== Array.isArray(initial)))) return initial
    return value as T
  } catch {
    return initial
  }
}

export function writeSessionDraft<T>(key: string, value: T) {
  try { sessionStorage.setItem(key, JSON.stringify({ value })) } catch { /* Keep editing when storage is unavailable. */ }
}

export function clearSessionDraft(key: string) {
  try {
    for (const stored of Object.keys(sessionStorage)) {
      if (stored === key || stored.startsWith(`${key}:`)) sessionStorage.removeItem(stored)
    }
  } catch { /* Storage may be disabled. */ }
}

// Optional keys let existing forms opt in without changing their save/cancel behavior.
export function useSessionDraft<T>(key: string | undefined, initial: T): [T, Dispatch<SetStateAction<T>>] {
  const [snapshot, setSnapshot] = useState(() => ({ key, value: readSessionDraft(key, initial) }))
  let value = snapshot.value
  if (snapshot.key !== key) {
    value = readSessionDraft(key, initial)
    setSnapshot({ key, value })
  }
  const setValue: Dispatch<SetStateAction<T>> = (action) => {
    setSnapshot((current) => {
      const previous = current.key === key ? current.value : readSessionDraft(key, initial)
      const next = typeof action === 'function' ? (action as (value: T) => T)(previous) : action
      if (key) writeSessionDraft(key, next)
      return { key, value: next }
    })
  }
  return [value, setValue]
}
