import { useEffect, useRef, useState } from 'react'
import {
  ChevronLeft,
  ChevronRight,
  Clock3,
  GripVertical,
} from 'lucide-react'

export type CalendarEvent = {
  id: string
  day: number
  startHour: number
  duration: number
  title: string
  type: string
}

type DragState = {
  id: string
  mode: 'move' | 'resize'
  startX: number
  startY: number
  originalDay: number
  originalStartHour: number
  originalDuration: number
  pointerId: number
  dayWidth: number
  element: HTMLDivElement
  deltaX: number
  deltaY: number
  moved: boolean
}

const HOUR_HEIGHT = 80
const TIME_COLUMN_WIDTH = 82
const DAY_COUNT = 4
const END_HOUR = 20

const START_HOUR = 13
const MIN_DURATION = 0.5
const MAX_DURATION = 8

function formatHour(hour: number) {
  const totalMinutes = Math.round(hour * 60)
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60

  const suffix = hours >= 12 ? 'PM' : 'AM'
  const displayHour = hours % 12 || 12

  return `${displayHour}:${minutes
    .toString()
    .padStart(2, '0')} ${suffix}`
}

function formatTimeRange(startHour: number, duration: number) {
  return `${formatHour(startHour)} – ${formatHour(
    startHour + duration,
  )}`
}

function snapToHalfHour(value: number) {
  return Math.round(value * 2) / 2
}

export function CalendarBoardRefactored({
  when,
  initialEvents = [],
  value,
  onChange,
  onOpenEvent,
  editable = true,
  actions,
  totalDays = 4,
}: {
  when: string
  initialEvents?: CalendarEvent[]
  value?: CalendarEvent[]
  onChange?: (events: CalendarEvent[]) => void
  onOpenEvent?: (event: CalendarEvent) => void
  editable?: boolean
  actions?: React.ReactNode
  totalDays?: number
}) {
  const [offset, setOffset] = useState(0)

  const [localEvents, setLocalEvents] = useState<CalendarEvent[]>(initialEvents)

  const events = value ?? localEvents
  const startHour = value ? 0 : START_HOUR
  const endHour = value ? 24 : END_HOUR
  const changeEvents = (next: CalendarEvent[]) => {
    if (onChange) onChange(next)
    else setLocalEvents(next)
  }

  const [draggingId, setDraggingId] = useState<string | null>(null)
  const dragRef = useRef<DragState | null>(null)
  const frameRef = useRef<number | null>(null)
  const calendarRef = useRef<HTMLDivElement | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const initialScrollHour = useRef(value?.length ? Math.min(...value.map((item) => item.startHour)) : 8)
  const controlled = value !== undefined

  useEffect(() => {
    if (scrollRef.current && controlled) {
      scrollRef.current.scrollTop = Math.max(0, initialScrollHour.current - 1) * HOUR_HEIGHT
    }
  }, [controlled])

  useEffect(() => () => {
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current)
  }, [])

  const times = Array.from({ length: endHour - startHour + (value ? 0 : 1) }, (_, index) => formatHour(startHour + index))
  const visibleDays = DAY_COUNT
  const days = Array.from({ length: visibleDays }, (_, i) => i)
  const startDate = when.match(/\d{4}-\d{2}-\d{2}/)?.[0]

  const handlePointerDown = (
    event: React.PointerEvent,
    calendarEvent: CalendarEvent,
    mode: 'move' | 'resize',
  ) => {
    if (!editable || event.button !== 0 || dragRef.current || !calendarRef.current) return
    const element = event.currentTarget.closest<HTMLDivElement>('[data-calendar-event]')
    if (!element) return

    event.preventDefault()
    event.stopPropagation()
    calendarRef.current.setPointerCapture(event.pointerId)
    dragRef.current = {
      id: calendarEvent.id,
      mode,
      startX: event.clientX,
      startY: event.clientY,
      originalDay: calendarEvent.day,
      originalStartHour: calendarEvent.startHour,
      originalDuration: calendarEvent.duration,
      pointerId: event.pointerId,
      dayWidth: (calendarRef.current.getBoundingClientRect().width - TIME_COLUMN_WIDTH) / visibleDays,
      element,
      deltaX: 0,
      deltaY: 0,
      moved: false,
    }
    setDraggingId(calendarEvent.id)
  }

  const updateDrag = (event: React.PointerEvent) => {
    const drag = dragRef.current
    if (!drag || event.pointerId !== drag.pointerId) return

    const deltaY = event.clientY - drag.startY
    drag.moved ||= Math.hypot(event.clientX - drag.startX, deltaY) > 4
    if (drag.mode === 'move') {
      drag.deltaX = Math.min(
        (Math.min(totalDays - 1, offset + DAY_COUNT - 1) - drag.originalDay) * drag.dayWidth,
        Math.max((offset - drag.originalDay) * drag.dayWidth, event.clientX - drag.startX),
      )
      drag.deltaY = Math.min(
        (endHour - drag.originalDuration - drag.originalStartHour) * HOUR_HEIGHT,
        Math.max((startHour - drag.originalStartHour) * HOUR_HEIGHT, deltaY),
      )
    } else {
      const maxDuration = Math.max(drag.originalDuration, Math.min(MAX_DURATION, endHour - drag.originalStartHour))
      drag.deltaY = Math.min(
        (maxDuration - drag.originalDuration) * HOUR_HEIGHT,
        Math.max((MIN_DURATION - drag.originalDuration) * HOUR_HEIGHT, deltaY),
      )
    }
  }

  const handlePointerMove = (event: React.PointerEvent) => {
    if (!dragRef.current || event.pointerId !== dragRef.current.pointerId) return
    updateDrag(event)
    if (frameRef.current !== null) return
    frameRef.current = requestAnimationFrame(() => {
      frameRef.current = null
      const drag = dragRef.current
      if (!drag) return
      if (drag.mode === 'move') {
        drag.element.style.transform = `translate3d(${drag.deltaX}px, ${drag.deltaY}px, 0)`
      } else {
        drag.element.style.height = `${Math.max(32, drag.originalDuration * HOUR_HEIGHT - 12 + drag.deltaY)}px`
      }
    })
  }

  const finishDrag = (event: React.PointerEvent, commit: boolean) => {
    const drag = dragRef.current
    if (!drag || event.pointerId !== drag.pointerId) return
    if (commit) updateDrag(event)
    if (frameRef.current !== null) {
      cancelAnimationFrame(frameRef.current)
      frameRef.current = null
    }
    drag.element.style.transform = ''
    drag.element.style.height = `${Math.max(32, drag.originalDuration * HOUR_HEIGHT - 12)}px`
    if (commit && drag.moved) {
      changeEvents(events.map((item) => {
        if (item.id !== drag.id) return item
        if (drag.mode === 'move') {
          return {
            ...item,
            day: drag.originalDay + Math.round(drag.deltaX / drag.dayWidth),
            startHour: drag.originalStartHour + snapToHalfHour(drag.deltaY / HOUR_HEIGHT),
          }
        }
        return {
          ...item,
          duration: drag.originalDuration + snapToHalfHour(drag.deltaY / HOUR_HEIGHT),
        }
      }))
    }
    dragRef.current = null
    setDraggingId(null)
    if (calendarRef.current?.hasPointerCapture(drag.pointerId)) {
      calendarRef.current.releasePointerCapture(drag.pointerId)
    }
    if (commit && !drag.moved && drag.mode === 'move') {
      const selected = events.find((item) => item.id === drag.id)
      if (selected) onOpenEvent?.(selected)
    }
  }

  const getEventStyle = (
    event: CalendarEvent,
  ) => {
    const top =
      (event.startHour - startHour) *
      HOUR_HEIGHT

    const height =
      event.duration * HOUR_HEIGHT - 12

    return {
      top,
      height: Math.max(height, 32),
    }
  }

  return (
    <section className="w-full">
      {/* Header */}
      <header className="mb-6 flex items-end justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-2xl font-semibold tracking-tight text-neutral-900">
              Calendar
            </h2>

            <span className="rounded-full bg-neutral-100 px-2.5 py-1 text-xs font-medium text-neutral-600">
              {totalDays ? `${totalDays} ${totalDays === 1 ? 'day' : 'days'}` : 'Dates not set'}
            </span>
          </div>

          <p className="mt-1.5 text-sm text-neutral-500">
            {when}
          </p>
        </div>

        {actions}
        {/* Navigation */}
        <div className="flex items-center gap-1.5 rounded-xl border border-neutral-200 bg-white p-1 shadow-sm">
          <button
            type="button"
            aria-label="Previous calendar days"
            disabled={offset === 0}
            onClick={() =>
              setOffset((value) =>
                Math.max(0, value - DAY_COUNT),
              )
            }
            className="flex h-8 w-8 items-center justify-center rounded-lg text-neutral-600 transition hover:bg-neutral-100 hover:text-neutral-900 disabled:cursor-not-allowed disabled:opacity-30"
          >
            <ChevronLeft
              size={17}
              strokeWidth={1.8}
            />
          </button>

          <button
            type="button"
            aria-label="Next calendar days"
            disabled={offset + DAY_COUNT >= totalDays}
            onClick={() =>
              setOffset((value) => value + DAY_COUNT)
            }
            className="flex h-8 w-8 items-center justify-center rounded-lg text-neutral-600 transition hover:bg-neutral-100 hover:text-neutral-900"
          >
            <ChevronRight
              size={17}
              strokeWidth={1.8}
            />
          </button>
        </div>
      </header>

      {/* Calendar */}
      <div className="overflow-hidden rounded-2xl border border-neutral-200 bg-white shadow-[0_2px_12px_rgba(0,0,0,0.04)]">
        <div ref={scrollRef} className={value ? 'max-h-[65vh] overflow-auto' : 'overflow-x-auto'}>
          <div
            ref={calendarRef}
            className="min-w-[820px]"
            onPointerMove={handlePointerMove}
            onPointerUp={(event) => finishDrag(event, true)}
            onPointerCancel={(event) => finishDrag(event, false)}
            onLostPointerCapture={(event) => finishDrag(event, false)}
          >
            {/* Day Header */}
            <div className="grid grid-cols-[82px_repeat(4,minmax(184px,1fr))]">
              {/* Time column */}
              <div className="border-b border-r border-neutral-200 bg-neutral-50/80 p-4">
                <span className="text-[11px] font-medium uppercase tracking-wider text-neutral-400">
                  Time
                </span>
              </div>

              {days.map((day) => totalDays && day + offset >= totalDays ? <div key={day} className="border-b border-r border-neutral-200 bg-white p-4" /> : (
                <div
                  key={day}
                  className="border-b border-r border-neutral-200 bg-white p-4"
                >
                  <div className="flex items-start justify-between">
                    <div>
                      <p className="text-sm font-semibold text-neutral-900">
                        {totalDays ? `Day ${day + 1 + offset}` : 'Unscheduled'}
                      </p>
                      {startDate && <time className="sr-only">
                        {new Date(Date.parse(startDate) + (day + offset) * 86400000)
                          .toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' })}
                      </time>}
                    </div>

                    {totalDays > 0 && day === 0 &&
                      offset === 0 && (
                        <span className="rounded-full bg-neutral-900 px-2 py-0.5 text-[10px] font-medium text-white">
                          Start
                        </span>
                      )}
                  </div>
                </div>
              ))}
            </div>

            {/* Timeline */}
            <div className="relative">
              {/* Grid */}
              <div className="grid grid-cols-[82px_repeat(4,minmax(184px,1fr))]">
                {times.map((time) => (
                  <div
                    key={time}
                    className="contents"
                  >
                    {/* Time */}
                    <div className="h-20 border-b border-r border-neutral-200 bg-neutral-50/40 px-3 py-3 text-right">
                      <span className="text-[11px] font-medium text-neutral-400">
                        {time}
                      </span>
                    </div>

                    {/* Empty calendar cells */}
                    {days.map((day) => (
                      <div
                        key={`${time}-${day}`}
                        className="h-20 border-b border-r border-neutral-200 bg-white transition hover:bg-neutral-50/60"
                      />
                    ))}
                  </div>
                ))}
              </div>

              {/* Events */}
              <div className="pointer-events-none absolute inset-0">
                {events.filter((event) => event.day >= offset && event.day < offset + DAY_COUNT).map((event) => {
                  const style =
                    getEventStyle(event)

                  const left = `calc(${TIME_COLUMN_WIDTH + 6}px + (100% - ${TIME_COLUMN_WIDTH}px) * ${(event.day - offset) / visibleDays})`
                  const width = `calc((100% - ${TIME_COLUMN_WIDTH}px) / ${visibleDays} - 12px)`
                  const isDragging = draggingId === event.id

                  return (
                    <div
                      key={event.id}
                      data-calendar-event={event.id}
                      title={event.title}
                      role={onOpenEvent ? 'button' : undefined}
                      tabIndex={onOpenEvent ? 0 : undefined}
                      aria-label={onOpenEvent ? `View details for ${event.title}` : undefined}
                      aria-haspopup={onOpenEvent ? 'dialog' : undefined}
                      onClick={(click) => {
                        // Editable pointer taps are handled on release because the grid captures the pointer.
                        if (!editable || click.detail === 0) onOpenEvent?.(event)
                      }}
                      onKeyDown={(key) => {
                        if (key.target === key.currentTarget && (key.key === 'Enter' || key.key === ' ')) {
                          key.preventDefault()
                          onOpenEvent?.(event)
                        }
                      }}
                      className={`pointer-events-auto absolute select-none ${editable ? 'touch-none' : ''}`}
                      style={{
                        top: style.top + 6,
                        left,
                        width,
                        height: style.height,
                        zIndex: isDragging ? 20 : 10,
                        willChange: isDragging ? 'transform, height' : undefined,
                      }}
                    >
                      {/* Event */}
                      <div
                        onPointerDown={(e) =>
                          handlePointerDown(
                            e,
                            event,
                            'move',
                          )
                        }
                        className={`group relative h-full ${editable ? 'cursor-grab' : onOpenEvent ? 'cursor-pointer' : 'cursor-default'} overflow-hidden rounded-xl border bg-emerald-50/95 p-2.5 shadow-sm transition-[border-color,box-shadow] ${
                          isDragging
                            ? 'cursor-grabbing border-emerald-300 shadow-lg'
                            : 'border-emerald-100 hover:border-emerald-200 hover:shadow-md'
                        } active:cursor-grabbing`}
                      >
                        {/* Drag indicator */}
                        <div className="absolute right-1 top-1/2 -translate-y-1/2 opacity-0 transition group-hover:opacity-40">
                          <GripVertical
                            size={14}
                            className="text-emerald-700"
                          />
                        </div>

                        <div className="flex items-start gap-2">
                          <div className="mt-1 h-2 w-2 shrink-0 rounded-full bg-emerald-500" />

                          <div className="min-w-0 flex-1">
                            <p className="truncate text-xs font-semibold text-emerald-950">
                              {event.title}
                            </p>

                            <div className="mt-1 flex items-center gap-1 text-[10px] text-emerald-700">
                              <Clock3
                                size={10}
                                strokeWidth={2}
                              />

                              <span>
                                {formatTimeRange(
                                  event.startHour,
                                  event.duration,
                                )}
                              </span>
                            </div>

                            {event.duration >=
                              1.5 && (
                              <p className="mt-1.5 truncate text-[10px] text-emerald-600">
                                {event.type}
                              </p>
                            )}
                          </div>
                        </div>

                        {/* Resize handle */}
                        <div
                          hidden={!editable}
                          aria-label={`Resize ${event.title}`}
                          onPointerDown={(e) =>
                            handlePointerDown(
                              e,
                              event,
                              'resize',
                            )
                          }
                          className="absolute bottom-0 left-0 right-0 flex h-3 cursor-ns-resize items-end justify-center opacity-0 transition group-hover:opacity-100"
                        >
                          <div className="mb-1 h-1 w-8 rounded-full bg-emerald-400" />
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Helper */}
      <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-neutral-500">
        <div className="flex items-center gap-2">
          <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" />
          <span>Activity</span>
        </div>

        <div className="flex items-center gap-2">
          <span className="h-2.5 w-2.5 rounded-full bg-sky-500" />
          <span>Stay</span>
        </div>

        <span className="text-neutral-400">
          {editable ? 'Drag to move · Drag bottom edge to resize' : 'Click Edit to change your schedule'}
        </span>
      </div>
    </section>
  )
}
