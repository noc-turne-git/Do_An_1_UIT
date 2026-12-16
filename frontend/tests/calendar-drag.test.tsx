import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { CalendarBoardRefactored } from '../src/features/itinerary/components/CalendarBoard'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function setup() {
  const view = render(<CalendarBoardRefactored when="December" initialEvents={[
    { id: 'xuan-huong', day: 0, startHour: 14, duration: 1, title: 'Lake', type: 'Nature' },
  ]} />)
  const card = view.container.querySelector<HTMLDivElement>('[data-calendar-event="xuan-huong"]')!
  const calendar = card.parentElement!.parentElement!.parentElement!
  vi.spyOn(calendar, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1082, 800))
  calendar.setPointerCapture = vi.fn()
  calendar.hasPointerCapture = vi.fn().mockReturnValue(true)
  calendar.releasePointerCapture = vi.fn()
  const frame = vi.fn<typeof requestAnimationFrame>().mockReturnValue(1)
  const cancel = vi.fn()
  vi.stubGlobal('requestAnimationFrame', frame)
  vi.stubGlobal('cancelAnimationFrame', cancel)
  const pointer = { pointerId: 1, button: 0, clientX: 100, clientY: 100 }
  return { view, card, calendar, frame, cancel, pointer }
}

it('previews continuously once per frame and snaps using the measured day width on release', () => {
  const { card, calendar, frame, cancel, pointer } = setup()
  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerMove(calendar, { ...pointer, clientX: 350, clientY: 110 })
  fireEvent.pointerMove(calendar, { ...pointer, clientX: 360, clientY: 113 })
  expect(frame).toHaveBeenCalledOnce()
  act(() => frame.mock.calls[0][0](0))
  expect(card.style.transform).toBe('translate3d(260px, 13px, 0)')
  expect(card.style.top).toBe('86px')
  fireEvent.pointerMove(calendar, { ...pointer, clientX: 365, clientY: 120 })
  fireEvent.pointerUp(calendar, { ...pointer, clientX: 365, clientY: 120 })
  expect(cancel).toHaveBeenCalledOnce()
  expect(card.style.transform).toBe('')
  expect(card.style.left).toContain('0.25')
  expect(card.style.top).toBe('126px')
  expect(calendar.releasePointerCapture).toHaveBeenCalledWith(1)
})

it('resizes continuously, cancels back to the original size and ignores other pointers', () => {
  const { card, calendar, frame, pointer } = setup()
  const resize = card.firstElementChild!.lastElementChild!
  fireEvent.pointerDown(resize, pointer)
  fireEvent.pointerMove(calendar, { ...pointer, pointerId: 2, clientY: 200 })
  expect(frame).not.toHaveBeenCalled()
  fireEvent.pointerMove(calendar, { ...pointer, clientY: 113 })
  act(() => frame.mock.calls[0][0](0))
  expect(card.style.height).toBe('81px')
  fireEvent.pointerCancel(calendar, pointer)
  expect(card.style.height).toBe('68px')
  fireEvent.pointerDown(resize, pointer)
  fireEvent.pointerUp(calendar, { ...pointer, clientY: 180 })
  expect(card.style.height).toBe('148px')
})

it('clamps movement at the calendar edges and cancels pending work on unmount', () => {
  const { view, card, calendar, frame, cancel, pointer } = setup()
  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerMove(calendar, { ...pointer, clientX: -500, clientY: -500 })
  act(() => frame.mock.calls[0][0](0))
  expect(card.style.transform).toBe('translate3d(0px, -80px, 0)')
  fireEvent.pointerUp(calendar, { ...pointer, clientX: -500, clientY: -500 })
  expect(card.style.top).toBe('6px')
  fireEvent.pointerDown(card.firstElementChild!, pointer)
  fireEvent.pointerMove(calendar, { ...pointer, clientY: 140 })
  view.unmount()
  expect(cancel).toHaveBeenCalledOnce()
})
