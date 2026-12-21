import type { SavedItinerary } from '../../itinerary/services/itineraryService'
import type { Trip } from '../types'

const dateFormat = new Intl.DateTimeFormat('en', { day: 'numeric', month: 'short', year: 'numeric' })

export function getTripWorkspaceView(tripId: string, title: string | null, saved: SavedItinerary | null): Trip {
  const days = saved?.itinerary.days ?? []
  const dateRange = days.length && days[0].date && days[days.length - 1].date ? [
    dateFormat.format(new Date(`${days[0].date}T00:00:00`)),
    dateFormat.format(new Date(`${days[days.length - 1].date}T00:00:00`)),
  ].filter((value, index, dates) => index === 0 || value !== dates[0]).join(' – ') : 'chưa cung cấp'
  const budget = saved?.details?.budget_total_vnd
  return {
    id: tripId, name: title ?? 'Trip', destination: saved?.details?.destination ?? title ?? 'Trip',
    duration: days.length ? `${days.length} days` : '',
    when: dateRange, budget: budget != null ? `${budget.toLocaleString('vi-VN')} VND` : '',
    cover: '', travelers: [], chats: [],
  }
}
