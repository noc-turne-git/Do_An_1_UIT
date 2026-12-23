import { useState, type ReactNode } from 'react'
import { getDestinationAreaIds } from '../../map/destinationViews'
import daLatCover from '../da-lat-cover.jpg'
import type { Trip } from '../types'

export function CardCover({ trip, image, className, fallback }: {
  trip?: Pick<Trip, 'cover' | 'suggestedCover' | 'destination'>
  image?: string
  className: string
  fallback: ReactNode
}) {
  const [failedSources, setFailedSources] = useState<string[]>([])
  // Hồ Xuân Hương by Bún bòa, CC0. https://commons.wikimedia.org/wiki/File:Phường_Xuân_Hương_-_Đà_Lạt.jpg
  const destinationCover = trip && getDestinationAreaIds(trip.destination).includes('da_lat') ? daLatCover : undefined
  const sources = trip ? [trip.cover, trip.suggestedCover, destinationCover] : [image]
  const src = sources.find((url) => url && !failedSources.includes(url))
  return src ? <img key={src} src={src} alt="" className={className}
    onError={() => setFailedSources((failed) => [...failed, src])} /> : fallback
}
