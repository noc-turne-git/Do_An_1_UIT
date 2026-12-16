import type { Trip } from '../types'

export function matchesTripStatus(trip: Pick<Trip, 'startDate' | 'endDate'>,
  status: 'all' | 'upcoming' | 'past', now = new Date()) {
  if (status === 'all') return true
  const lastDay = trip.endDate ?? trip.startDate
  if (!lastDay) return false
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map(value => String(value).padStart(2, '0')).join('-')
  return status === 'past' ? lastDay < today : lastDay >= today
}
