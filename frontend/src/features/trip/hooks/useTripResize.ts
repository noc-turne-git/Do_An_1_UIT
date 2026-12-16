import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from 'react'

const MIN = 28
const DEFAULT = 33.33
const MAX = 55
const clamp = (value: number) => Math.max(MIN, Math.min(MAX, value))

interface Drag {
  id: number
  startX: number
  startWidth: number
  layoutWidth: number
  width: number
  frame: number | null
}

export function useTripResize() {
  const panel = useRef<HTMLElement>(null)
  const drag = useRef<Drag | null>(null)
  const [width, setWidth] = useState(DEFAULT)
  const [resizing, setResizing] = useState(false)

  useEffect(() => () => {
    if (drag.current?.frame != null) cancelAnimationFrame(drag.current.frame)
    drag.current = null
  }, [])

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || !event.isPrimary || drag.current) return
    const layoutWidth = event.currentTarget.parentElement?.getBoundingClientRect().width
    if (!layoutWidth) return
    event.preventDefault()
    event.currentTarget.focus({ preventScroll: true })
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { id: event.pointerId, startX: event.clientX, startWidth: width, layoutWidth, width, frame: null }
    setResizing(true)
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const session = drag.current
    if (!session || session.id !== event.pointerId) return
    const next = clamp(session.startWidth + (event.clientX - session.startX) * 100 / session.layoutWidth)
    if (session.width === next) return
    session.width = next
    if (session.frame !== null) return
    // Preview only the sidebar width. React commits the final size on release.
    const handle = event.currentTarget
    session.frame = requestAnimationFrame(() => {
      session.frame = null
      panel.current?.style.setProperty('--trip-sidebar-width', `${session.width}%`)
      handle.setAttribute('aria-valuenow', String(Math.round(session.width)))
    })
  }

  function finish(event: PointerEvent<HTMLDivElement>) {
    const session = drag.current
    if (!session || session.id !== event.pointerId) return
    if (session.frame !== null) cancelAnimationFrame(session.frame)
    drag.current = null
    // A release may arrive before the last frame, even back at the starting size.
    panel.current?.style.setProperty('--trip-sidebar-width', `${session.width}%`)
    event.currentTarget.setAttribute('aria-valuenow', String(Math.round(session.width)))
    setWidth(session.width)
    setResizing(false)
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (drag.current) return
    const keys = { ArrowLeft: width - 2, ArrowRight: width + 2, Home: MIN, End: MAX }
    if (!Object.hasOwn(keys, event.key)) return
    event.preventDefault()
    setWidth(clamp(keys[event.key as keyof typeof keys]))
  }

  return {
    resizing,
    sidebar: { ref: panel, style: { '--trip-sidebar-width': `${width}%` } as CSSProperties },
    separator: {
      'aria-valuemin': MIN, 'aria-valuemax': MAX, 'aria-valuenow': Math.round(width),
      onPointerDown, onPointerMove, onPointerUp: finish, onPointerCancel: finish,
      onLostPointerCapture: finish, onDoubleClick: () => setWidth(DEFAULT), onKeyDown,
    },
  }
}
