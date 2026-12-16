import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useTripResize } from '../src/features/trip/hooks/useTripResize'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function setup() {
  const rendered = vi.fn()
  function Workspace() {
    const { sidebar, separator } = useTripResize()
    rendered()
    return <div><section {...sidebar} /><div role="separator" {...separator} /></div>
  }
  const view = render(<Workspace />)
  const handle = view.getByRole('separator')
  handle.setPointerCapture = vi.fn()
  const bounds = vi.spyOn(handle.parentElement!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 600))
  const frame = vi.fn<typeof requestAnimationFrame>().mockReturnValue(1)
  const cancel = vi.fn()
  vi.stubGlobal('requestAnimationFrame', frame)
  vi.stubGlobal('cancelAnimationFrame', cancel)
  const pointer = { pointerId: 1, isPrimary: true, button: 0 }
  fireEvent.pointerDown(handle, { ...pointer, clientX: 330 })
  const move = (clientX: number) => fireEvent.pointerMove(handle, { ...pointer, clientX })
  const width = () => handle.previousElementSibling!.getAttribute('style')
  return { handle, move, width, pointer, frame, cancel, rendered, bounds, view }
}

it('measures once and previews only the last move without re-rendering the workspace', () => {
  const { handle, move, width, pointer, frame, cancel, rendered, bounds } = setup()
  rendered.mockClear()
  move(350)
  move(380)
  move(430)
  expect(frame).toHaveBeenCalledOnce()
  frame.mock.calls[0][0](0)
  expect(width()).toContain('43.33%')
  expect(bounds).toHaveBeenCalledOnce()
  expect(rendered).not.toHaveBeenCalled()
  move(330)
  fireEvent.pointerUp(handle, { ...pointer, clientX: 330 })
  expect(cancel).toHaveBeenCalledOnce()
  expect(width()).toContain('33.33%')
  expect(handle.getAttribute('aria-valuenow')).toBe('33')
})

it('clamps drag, stops on cancel, supports keyboard and resets on double click', () => {
  const { handle, move, width, pointer } = setup()
  move(950)
  fireEvent.pointerCancel(handle, pointer)
  move(100)
  expect(width()).toContain('55%')
  fireEvent.keyDown(handle, { key: 'Home' })
  expect(width()).toContain('28%')
  fireEvent.keyDown(handle, { key: 'ArrowRight' })
  expect(width()).toContain('30%')
  fireEvent.doubleClick(handle)
  expect(width()).toContain('33.33%')
})

it('cancels a pending resize when leaving the trip', () => {
  const { move, view, cancel } = setup()
  move(420)
  view.unmount()
  expect(cancel).toHaveBeenCalledOnce()
})
