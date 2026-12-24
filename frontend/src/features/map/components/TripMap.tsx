import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Map as LibreMap, Marker, Popup, NavigationControl, FullscreenControl, AttributionControl, LngLatBounds, setWorkerUrl, type GeoJSONSource } from 'maplibre-gl'
import { Search, LocateFixed, X, Star } from 'lucide-react'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import 'maplibre-gl/dist/maplibre-gl.css'
import { buildMapModel, buildRouteLines, CATEGORY_META, dayColor } from '../model'
import type { MapPlace, MapPlaceCategory, MapView, TripMapProps } from '../types'
import { isInlineImage } from '../../place/services/inlineImage'
import './TripMap.css'

setWorkerUrl(workerUrl)
const EMPTY_PLACES: readonly MapPlace[] = []
const EMPTY_DAYS = [] as const
const DEFAULT_VIEW: MapView = { center: [106.3, 16.1], zoom: 4.5 }

const ICON_PATHS: Record<MapPlaceCategory, string> = {
  restaurant: 'M4 3v6a3 3 0 0 0 6 0V3M7 3v18M20 21V3c-4 2-5 8-1 10h1',
  cafe: 'M3 8h13v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4ZM16 9h2a3 3 0 1 1 0 6h-2M6 2v3M10 2v3M14 2v3',
  hotel: 'M3 18V7M21 18V7M3 14h18M3 10h18v8H3ZM6 10V5h12v5M12 5v5',
  attraction: 'M3 21h18M5 21V10M10 21V10M15 21V10M20 21V10M2 7l10-5 10 5ZM2 10h20',
  other: 'M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0ZM12 7v6M9 10h6',
}

function categoryFor(place: MapPlace) {
  return place.category && Object.hasOwn(CATEGORY_META, place.category) ? place.category : 'other'
}

function markerContent(category: MapPlaceCategory, orders: number[]) {
  const pin = document.createElement('span')
  pin.className = 'trip-map-pin'
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('viewBox', '0 0 24 24')
  svg.setAttribute('fill', 'none')
  svg.setAttribute('stroke', 'currentColor')
  svg.setAttribute('stroke-width', '1.9')
  svg.setAttribute('stroke-linecap', 'round')
  svg.setAttribute('stroke-linejoin', 'round')
  svg.setAttribute('aria-hidden', 'true')
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path')
  path.setAttribute('d', ICON_PATHS[category])
  svg.append(path)
  pin.append(svg)
  if (orders.length) {
    const badge = document.createElement('span')
    badge.className = 'trip-map-order'
    badge.textContent = orders.join('/')
    pin.append(badge)
  }
  return pin
}

function safeImageUrl(value?: string) {
  if (!value) return null
  if (isInlineImage(value)) return value
  try {
    const url = new URL(value, window.location.origin)
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null
  } catch { return null }
}

function PlacePreview({ place, onOpenDetails }: { place: MapPlace; onOpenDetails?: () => void }) {
  const imageUrl = safeImageUrl(place.image?.url)
  const rating = typeof place.rating === 'number' && Number.isFinite(place.rating) && place.rating >= 0 && place.rating <= 5 ? place.rating : null
  return <article className={`trip-map-details${onOpenDetails ? ' trip-map-details--clickable' : ''}`} onClick={onOpenDetails ? (event) => {
    if (!(event.target as Element).closest('button')) onOpenDetails()
  } : undefined}>
    {imageUrl && <figure><img src={imageUrl} alt={place.name} onError={(event) => { event.currentTarget.hidden = true }} />
      {place.image?.attribution && <figcaption>{place.image.attribution}</figcaption>}</figure>}
    <span className="trip-map-eyebrow">{CATEGORY_META[categoryFor(place)].label}</span>
    <h3>{onOpenDetails ? <button type="button" aria-label={`View details for ${place.name}`} aria-haspopup="dialog" onClick={onOpenDetails}>{place.name}</button> : place.name}</h3>
    {place.address && <p className="trip-map-preview-address">{place.address}</p>}
    {rating !== null && <p className="trip-map-rating"><Star size={13} fill="currentColor" /> {rating.toFixed(1)} / 5{typeof place.reviewCount === 'number' && place.reviewCount >= 0 && Number.isFinite(place.reviewCount) ? ` · ${place.reviewCount.toLocaleString('vi-VN')} đánh giá` : ''}</p>}
    {place.cost && <p>{place.cost}</p>}
    {onOpenDetails && <span className="trip-map-preview-link">Xem chi tiết →</span>}
  </article>
}

export function TripMap({ places = EMPTY_PLACES, days = EMPTY_DAYS, routes, legProvenance, routeMode = 'car', destination = 'Bản đồ du lịch', destinationControl, initialView = DEFAULT_VIEW, selectedPlaceId, onSelectPlace, onOpenPlaceDetails, showPlaceList = true, fitBoundsOnRoutes = false, className = '' }: TripMapProps) {
  const section = useRef<HTMLElement>(null)
  const container = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const mapRef = useRef<LibreMap | null>(null)
  const fitRef = useRef<() => void>(() => {})
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [retry, setRetry] = useState(0)
  const [dayId, setDayId] = useState<string | null>(null)
  const [localSelection, setLocalSelection] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<MapPlaceCategory | 'all'>('all')
  const activeDay = days.some((day) => day.id === dayId) ? dayId : null
  const model = useMemo(() => buildMapModel(places, days, activeDay, { query, category }), [places, days, activeDay, query, category])
  const { lines, pending, unavailable, estimated } = useMemo(() => buildRouteLines(model.legs, routes, legProvenance), [model, routes, legProvenance])
  const selected = selectedPlaceId === undefined ? localSelection : selectedPlaceId
  function selectPlace(place: MapPlace | null) {
    setLocalSelection(place?.id ?? null)
    onSelectPlace?.(place)
  }
  const choose = useEffectEvent(selectPlace)
  const getModel = useEffectEvent(() => model)
  const getLines = useEffectEvent(() => lines)
  const getInitialView = useEffectEvent(() => initialView)
  const getSelected = useEffectEvent(() => selected)
  const handleMarker = useEffectEvent((id: string) => { const place = model.byId.get(id); if (place) choose(place) })
  const openDetails = useEffectEvent((place: MapPlace) => onOpenPlaceDetails?.(place))
  const canOpenDetails = Boolean(onOpenPlaceDetails)
  function filterDay(id: string | null) {
    selectPlace(null)
    setDayId(id)
  }

  useEffect(() => {
    if (!container.current) return
    let map: LibreMap
    try {
      map = new LibreMap({ container: container.current, style: 'https://tiles.openfreemap.org/styles/positron',
        ...getInitialView(), attributionControl: false })
    } catch {
      queueMicrotask(() => setError('Không khởi tạo được WebGL. Hãy dùng trình duyệt hỗ trợ WebGL và thử lại.'))
      return
    }
    mapRef.current = map
    map.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    map.addControl(new FullscreenControl({ container: section.current! }), 'top-right')
    map.addControl(new AttributionControl({ compact: false }), 'bottom-right')
    const markers = new Map<string, Marker>()
    // MapLibre already observes container changes and throttles WebGL resizes.
    let renderedModel: ReturnType<typeof buildMapModel> | undefined
    let renderedSelection: string | null | undefined
    const timer = window.setTimeout(() => setError('Bản đồ tải chậm. Kiểm tra kết nối và thử tải lại.'), 20000)
    map.on('error', () => setError('Không tải được một phần bản đồ. Kiểm tra kết nối hoặc thử tải lại.'))
    map.on('load', () => {
      window.clearTimeout(timer)
      setError(null)
      map.addSource('trip-places', { type: 'geojson', data: getModel().points, cluster: true, clusterRadius: 48, clusterMaxZoom: 15 })
      map.addSource('trip-order', { type: 'geojson', data: getLines() })
      map.addLayer({ id: 'trip-order-estimated', type: 'line', source: 'trip-order', filter: ['has', 'estimated'],
        layout: { 'line-cap': 'round' }, paint: {
          'line-color': ['get', 'color'], 'line-width': 3, 'line-dasharray': [0.5, 2], 'line-opacity': 0.8,
        } })
      map.addLayer({ id: 'trip-order', type: 'line', source: 'trip-order', filter: ['!', ['has', 'estimated']], paint: {
        'line-color': ['get', 'color'], 'line-width': 3, 'line-dasharray': [2, 2], 'line-opacity': 0.8,
      } })
      map.addLayer({ id: 'trip-clusters', type: 'circle', source: 'trip-places', filter: ['has', 'point_count'],
        paint: { 'circle-color': '#243c46', 'circle-radius': 22, 'circle-stroke-width': 4, 'circle-stroke-color': '#ffffff' } })
      map.addLayer({ id: 'trip-cluster-count', type: 'symbol', source: 'trip-places', filter: ['has', 'point_count'],
        layout: { 'text-field': '{point_count_abbreviated}', 'text-font': ['Noto Sans Regular'], 'text-size': 13 }, paint: { 'text-color': '#ffffff' } })
      map.addLayer({ id: 'trip-place-names', type: 'symbol', source: 'trip-places', minzoom: 14,
        filter: ['!', ['has', 'point_count']], layout: {
          'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'], 'text-size': 11,
          'text-offset': [0, 2.1], 'text-anchor': 'top', 'text-max-width': 12, 'text-allow-overlap': false,
        }, paint: { 'text-color': '#263c45', 'text-halo-color': '#ffffff', 'text-halo-width': 2 } })
      map.on('click', 'trip-clusters', async (event) => {
        const feature = event.features?.[0]
        if (!feature || feature.geometry.type !== 'Point') return
        try {
          const zoom = await (map.getSource('trip-places') as GeoJSONSource).getClusterExpansionZoom(feature.properties.cluster_id)
          if (mapRef.current === map) map.easeTo({ center: feature.geometry.coordinates as [number, number], zoom })
        } catch { /* Source can disappear on unmount or retry. */ }
      })
      map.on('mouseenter', 'trip-clusters', () => { map.getCanvas().style.cursor = 'pointer' })
      map.on('mouseleave', 'trip-clusters', () => { map.getCanvas().style.cursor = '' })
      setReady(true)
    })
    // Accessible HTML markers; the GeoJSON source owns clustering.
    map.on('render', () => {
      if (!map.getSource('trip-places') || !map.isSourceLoaded('trip-places')) return
      const current = getModel()
      const selection = getSelected()
      const unchanged = current === renderedModel && selection === renderedSelection
      const visibleIds = new Set<string>()
      for (const feature of map.querySourceFeatures('trip-places', { filter: ['!', ['has', 'point_count']] })) {
        const id = String(feature.properties?.placeId)
        const place = current.byId.get(id)
        if (!current.visibleIds.has(id)) continue
        if (!place || visibleIds.has(id)) continue
        visibleIds.add(id)
        if (unchanged && markers.has(id)) continue
        const kind = categoryFor(place)
        const category = CATEGORY_META[kind]
        const visits = current.visits(id)
        let marker = markers.get(id)
        if (!marker) {
          const button = document.createElement('button')
          button.type = 'button'
          button.className = 'trip-map-marker'
          button.onclick = () => handleMarker(id)
          marker = new Marker({ element: button }).setLngLat([place.longitude!, place.latitude!]).addTo(map)
          markers.set(id, marker)
        }
        const element = marker.getElement()
        const label = `${place.name} · ${category.label}${visits.map((visit) => ` · ${visit.label}, điểm ${visit.order}`).join('')}`
        element.setAttribute('aria-label', label)
        element.title = label
        element.setAttribute('aria-pressed', String(selection === id))
        element.style.setProperty('--marker-color', visits[0]?.color ?? category.color)
        element.style.setProperty('--category-color', category.color)
        element.style.background = visits.length > 1 ? `linear-gradient(120deg, ${visits.map((visit, index) => `${visit.color} ${index * 100 / visits.length}% ${(index + 1) * 100 / visits.length}%`).join(',')})` : ''
        const signature = `${kind}:${visits.map((visit) => visit.order).join('/')}`
        if (element.dataset.content !== signature) {
          element.replaceChildren(markerContent(kind, visits.map((visit) => visit.order)))
          element.dataset.content = signature
        }
        const previous = marker.getLngLat()
        if (previous.lng !== place.longitude || previous.lat !== place.latitude) marker.setLngLat([place.longitude!, place.latitude!])
      }
      for (const [id, marker] of markers) if (!visibleIds.has(id)) { marker.remove(); markers.delete(id) }
      renderedModel = current
      renderedSelection = selection
    })
    return () => {
      window.clearTimeout(timer)
      markers.forEach((marker) => marker.remove())
      fitRef.current = () => {}
      mapRef.current = null
      map.remove()
    }
  }, [retry])

  // Route responses must not reset the camera, markers, or an open popup.
  useEffect(() => {
    if (!ready) return
    const source = mapRef.current?.getSource('trip-order') as GeoJSONSource | undefined
    source?.setData(lines)
    if (fitBoundsOnRoutes) fitRef.current()
  }, [fitBoundsOnRoutes, lines, ready])

  useEffect(() => {
    const map = mapRef.current
    if (!ready || !map?.getSource('trip-places')) return
    ;(map.getSource('trip-places') as GeoJSONSource).setData(model.points)
    const fit = () => {
      if (!model.visible.length) { if (!model.valid.length) map.jumpTo(initialView); return }
      const bounds = new LngLatBounds()
      model.visible.forEach((place) => bounds.extend([place.longitude!, place.latitude!]))
      for (const line of getLines().features) {
        for (const [lng, lat] of line.geometry.coordinates) bounds.extend([lng, lat])
      }
      map.fitBounds(bounds, { padding: 65, maxZoom: 14, duration: 500 })
    }
    fitRef.current = fit
    fit()
  }, [model, ready, initialView])

  useEffect(() => {
    list.current?.querySelector<HTMLElement>('[aria-pressed="true"]')?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
  }, [selected])

  useEffect(() => {
    const map = mapRef.current
    const place = model.visible.find((item) => item.id === selected)
    if (!ready || !map || !place) return
    const content = document.createElement('div')
    const root = createRoot(content)
    root.render(<PlacePreview place={place} onOpenDetails={canOpenDetails ? () => openDetails(place) : undefined} />)
    const popup = new Popup({ maxWidth: '290px', anchor: 'bottom', offset: 24, closeOnClick: false })
      .setLngLat([place.longitude!, place.latitude!]).setDOMContent(content).addTo(map)
    const onClose = () => choose(null)
    popup.on('close', onClose)
    map.easeTo({ center: [place.longitude!, place.latitude!], offset: [0, (container.current?.clientHeight ?? 0) * 0.35],
      zoom: Math.max(map.getZoom(), 16), duration: 500 })
    return () => { popup.off('close', onClose); popup.remove(); queueMicrotask(() => root.unmount()) }
  }, [model, ready, selected, canOpenDetails])

  return <section ref={section} className={`trip-map ${className}`} aria-label={`Bản đồ ${destination}`}>
    <header className="trip-map-toolbar"><div><span className="trip-map-eyebrow">KHÁM PHÁ TRÊN BẢN ĐỒ</span>{destinationControl ?? <h2>{destination}</h2>}</div>
      <button type="button" onClick={() => fitRef.current()}><LocateFixed size={14} /> Vừa khung</button></header>
    {days.length > 0 && <nav className="trip-map-days" aria-label="Lọc ngày tham quan">
      <button aria-pressed={activeDay === null} onClick={() => filterDay(null)}>Tất cả</button>
      {days.map((day, index) => <button key={day.id} aria-pressed={activeDay === day.id} onClick={() => filterDay(day.id)}>
        <i style={{ background: dayColor(index) }} />{day.label}</button>)}
    </nav>}
    <div className={`trip-map-body${showPlaceList ? '' : ' trip-map-body--canvas-only'}`}>
      {showPlaceList && <aside className="trip-map-sidebar" aria-label="Danh sách địa điểm trên bản đồ">
        <div className="trip-map-filters"><label className="trip-map-search"><Search size={15} /><input aria-label="Tìm địa điểm theo tên" type="search" placeholder="Tìm địa điểm…" value={query} onChange={(event) => { selectPlace(null); setQuery(event.target.value) }} /></label>
          <select aria-label="Lọc loại địa điểm" value={category} onChange={(event) => { selectPlace(null); setCategory(event.target.value as MapPlaceCategory | 'all') }}><option value="all">Tất cả loại địa điểm</option>{Object.entries(CATEGORY_META).map(([key, meta]) => <option key={key} value={key}>{meta.label}</option>)}</select>
          <div className="trip-map-results"><span>{model.visible.length} / {model.valid.length} địa điểm</span>{(query || category !== 'all') && <button aria-label="Xóa tìm kiếm và bộ lọc loại" onClick={() => { selectPlace(null); setQuery(''); setCategory('all') }}><X size={12} /> Xóa lọc</button>}</div>
        </div>
        <ul ref={list} className="trip-map-place-list">{model.visible.map((place) => {
          const meta = CATEGORY_META[categoryFor(place)]
          return <li key={place.id}><button aria-label={`Chọn địa điểm ${place.name}`} aria-pressed={place.id === selected} onClick={() => selectPlace(place)}>
            <span className="trip-map-list-icon" style={{ color: meta.color }}>{meta.icon}</span><span><strong>{place.name}</strong><small>{meta.label}</small>
              {model.visits(place.id).length > 0 && <span className="trip-map-visit-tags">{model.visits(place.id).map((visit, index) => <span key={index} style={{ color: visit.color }}>{visit.label} · #{visit.order}</span>)}</span>}
            </span></button></li>
        })}</ul>
        {!model.visible.length && <p className="trip-map-list-empty">{model.valid.length ? 'Không có địa điểm khớp bộ lọc.' : 'Chưa có địa điểm với tọa độ hợp lệ.'}</p>}
      </aside>}
      <div className="trip-map-stage"><div className="trip-map-canvas" ref={container} />
      {!ready && !error && <p className="trip-map-notice" role="status">Đang tải bản đồ…</p>}
      {error && <div role="alert" className="trip-map-notice">{error} <button onClick={() => { setReady(false); setError(null); setRetry((value) => value + 1) }}>Tải lại</button></div>}
      {ready && !model.visible.length && <p className="trip-map-notice" role="status">{model.valid.length ? 'Không có địa điểm khớp ngày hoặc bộ lọc.' : 'Chưa có địa điểm có tọa độ hợp lệ.'}</p>}
      </div>
    </div>
    {days.length > 0 && <footer className="trip-map-footer">
      <p aria-live="polite"><b>┄</b> Tuyến {({ car: 'ô tô', motorbike: 'xe máy', walking: 'đi bộ', bicycle: 'xe đạp' } as Record<string, string>)[routeMode] ?? 'đường bộ'} theo ngày
        {legProvenance?.roadLegKeys?.size !== 0 && <> · <a href="https://project-osrm.org/" target="_blank" rel="noreferrer">OSRM</a></>}
        {' · '}<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap</a> · <a href="https://www.openstreetmap.org/fixthemap" target="_blank" rel="noreferrer">Sửa bản đồ</a>.{' '}
        {estimated > 0 && 'Nét chấm biểu thị chặng ước tính đường chim bay. '}
        {pending > 0 && 'Đang tải đường đi. '}
        {unavailable > 0 && `Chưa có đường đi cho ${unavailable} chặng. `}
        Viền theo ngày, lõi theo loại. Số là thứ tự trong ngày.</p>
    </footer>}
  </section>
}
