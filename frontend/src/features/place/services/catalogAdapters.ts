import type { CatalogMapRow } from './mapPlaceService'
import type { MapPlace } from '../../map/types'
import { categoryFromTypes } from '../../map/model'
import type { Place } from '../types'
import { isInlineImage } from './inlineImage'

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

export function catalogPrice(value: unknown): string | null {
  const price = object(value)
  if (!price || price.price_status === 'UNKNOWN') return null
  const low = price.min, high = price.max
  if (typeof low !== 'number' || typeof high !== 'number' || !Number.isSafeInteger(low) || !Number.isSafeInteger(high) || low < 0 || high < low) return null
  if (price.price_status === 'VERIFIED_FREE' && low === 0 && high === 0) return 'Miễn phí (theo dữ liệu đã lưu)'
  if (price.price_status === 'ESTIMATED_FREE' && low === 0 && high === 0) return 'Miễn phí (ước tính)'
  const currency = typeof price.currency === 'string' ? price.currency : ''
  return `${low.toLocaleString('vi-VN')}–${high.toLocaleString('vi-VN')} ${currency}${price.price_status === 'ESTIMATED' ? ' (ước tính)' : ''}`.trim()
}

export function catalogHours(value: unknown, verified: boolean | null): string | null {
  const hours = object(value)
  if (!hours) return typeof value === 'string' && value.trim() ? value : null
  const weekday = ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN']
  const weekly = Array.isArray(hours.weekly_schedule) ? hours.weekly_schedule.flatMap((entry: unknown) => {
    const day = object(entry)
    if (!day || typeof day.weekday !== 'number' || !Number.isInteger(day.weekday) || day.weekday < 1 || day.weekday > 7) return []
    const label = weekday[day.weekday - 1]
    if (day.is_closed === true) return [`${label}: đóng cửa`]
    return typeof day.open === 'string' && typeof day.close === 'string' ? [`${label}: ${day.open}–${day.close}`] : []
  }) : []
  // Collapse only complete weeks with exactly one identical interval per day.
  const interval = weekly[0]?.slice(4)
  const schedule = weekly.length === 7 && weekday.every((label) => weekly.includes(`${label}: ${interval}`))
    ? [`T2–CN: ${interval}`] : weekly
  const special = Array.isArray(hours.special_hours) ? hours.special_hours.flatMap((entry: unknown) => {
    const day = object(entry)
    if (!day || typeof day.date !== 'string') return []
    if (day.is_closed === true) return [`${day.date}: đóng cửa`]
    return typeof day.open === 'string' && typeof day.close === 'string' ? [`${day.date}: ${day.open}–${day.close}`] : []
  }) : []
  if (!weekly.length && !special.length) return null
  return [...schedule, ...special, ...(typeof hours.timezone === 'string' ? [hours.timezone] : []), ...(!verified ? ['Giờ chưa được xác minh'] : [])].join('\n')
}

export function catalogImage(value: unknown): MapPlace['image'] {
  for (const entry of Array.isArray(value) ? value : [value]) {
    const photo = object(entry)
    if (!photo || typeof photo.url !== 'string') continue
    try {
      const url = new URL(photo.url)
      // Never invoke Google Places Photo endpoints or synthesize a photo URL/key.
      if ((!['http:', 'https:'].includes(url.protocol) && !isInlineImage(photo.url)) || /(^|\.)googleapis\.com\.?$/.test(url.hostname)) continue
      const attribution = Array.isArray(photo.attributions) ? photo.attributions.filter((item: unknown) => typeof item === 'string').join(' · ') : undefined
      return { url: url.href, attribution }
    } catch { /* Ignore a malformed optional image. */ }
  }
  return undefined
}

export function catalogCategory(row: Pick<CatalogMapRow, 'primary_taxonomy' | 'category' | 'taxonomy_tags' | 'types'>) {
  return categoryFromTypes([row.primary_taxonomy ?? '', row.category ?? '', ...(row.taxonomy_tags ?? []), ...(row.types ?? [])].filter(Boolean))
}

export type PlaceAddressParts = {
  full: string
  houseNumber: string | null
  street: string | null
}

/** Extract only an explicit house number and street from the catalog address. */
export function placeAddressParts(address: string | null | undefined): PlaceAddressParts {
  const full = address?.trim() ?? ''
  if (!full) return { full, houseNumber: null, street: null }

  const match = full.match(/^\s*(?<houseNumber>\d+[A-Za-z]?(?:\s*[-–]\s*\d+[A-Za-z]?)?(?:\s*\/\s*\d+[A-Za-z]?)?(?:\s*\([^)]*\))?)\s+(?<street>[^,]+)/u)
  return {
    full,
    houseNumber: match?.groups?.houseNumber?.trim() ?? null,
    street: match?.groups?.street?.trim() ?? null,
  }
}

export function catalogToMapPlace(row: CatalogMapRow): MapPlace {
  return { id: row.place_id, name: row.name, latitude: row.latitude, longitude: row.longitude,
    roadAccess: row.routing_latitude != null && row.routing_longitude != null && row.routing_label
      ? { latitude: row.routing_latitude, longitude: row.routing_longitude, label: row.routing_label } : undefined,
    address: row.address, category: catalogCategory(row),
    rating: row.rating, reviewCount: row.user_rating_count, image: catalogImage(row.photos),
    cost: catalogPrice(row.price), openingHours: catalogHours(row.opening_hours, row.opening_hours_verified),
    sourceLabel: row.source ? `Nguồn: ${row.source}` : 'Dữ liệu đã lưu · Chưa có thông tin nguồn' }
}

const CARD_CATEGORIES = { restaurant: 'Restaurants', cafe: 'Cafes', hotel: 'Stays', attraction: 'Attractions', other: 'Locations' }

export function catalogToPlace(row: CatalogMapRow): Place {
  const mapPlace = catalogToMapPlace(row)
  return {
    id: mapPlace.id, areaId: row.area_id, name: mapPlace.name, category: CARD_CATEGORIES[mapPlace.category ?? 'other'],
    location: row.address ?? '', rating: row.rating == null ? '' : String(row.rating),
    image: mapPlace.image?.url ?? '', latitude: row.latitude, longitude: row.longitude, mapPlace,
  }
}
