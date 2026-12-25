import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NewTripModal } from '../src/features/trip/components/NewTripModal'
import { useAuthStore } from '../src/features/auth/store/useAuthStore'
import { sessionDraftKey, useSessionDraft } from '../src/hooks/useSessionDraft'

vi.mock('../src/features/place/hooks/usePlaces', () => ({ usePlaceAreas: () => ({ data: [] }) }))

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  useAuthStore.setState({ user: null })
})

it('restores drafts after remount and keeps accounts and conversations separate', () => {
  const key = sessionDraftKey('user', 'chat', 'first')
  const first = renderHook(() => useSessionDraft(key, ''))
  act(() => first.result.current[1]('Chưa gửi tin nhắn'))
  first.unmount()
  const next = renderHook(({ user, chat }) => useSessionDraft(sessionDraftKey(user, 'chat', chat), ''), {
    initialProps: { user: 'user', chat: 'first' },
  })
  expect(next.result.current[0]).toBe('Chưa gửi tin nhắn')
  next.rerender({ user: 'user', chat: 'second' })
  expect(next.result.current[0]).toBe('')
  act(() => next.result.current[1]('Bản nháp thứ hai'))
  next.rerender({ user: 'other', chat: 'first' })
  expect(next.result.current[0]).toBe('')
  next.rerender({ user: 'user', chat: 'first' })
  expect(next.result.current[0]).toBe('Chưa gửi tin nhắn')
})

it('restores new trip text and an unsaved traveler modal, then starts a fresh draft after planning', () => {
  const onCreate = vi.fn()
  const props = { open: true, onClose: vi.fn(), onCreate }
  const first = render(<NewTripModal {...props} />)
  fireEvent.change(screen.getByRole('textbox', { name: /Trip ideas or requests/ }), { target: { value: 'Đi biển cùng gia đình' } })
  fireEvent.click(screen.getByRole('button', { name: /Who/ }))
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Adults count' }), { target: { value: '4' } })
  first.unmount()

  const refreshed = render(<NewTripModal {...props} />)
  expect((screen.getByRole('spinbutton', { name: 'Adults count' }) as HTMLInputElement).value).toBe('4')
  fireEvent.click(screen.getByRole('button', { name: 'Update' }))
  expect((screen.getByRole('textbox', { name: /Trip ideas or requests/ }) as HTMLTextAreaElement).value).toBe('Đi biển cùng gia đình')
  expect(screen.getByRole('button', { name: /Who\s*4 travelers/ })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Start planning' }))
  expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ travelers: 4, prompt: 'Đi biển cùng gia đình' }))
  refreshed.unmount()

  render(<NewTripModal {...props} />)
  expect((screen.getByRole('textbox', { name: /Trip ideas or requests/ }) as HTMLTextAreaElement).value).toBe('')
  expect(screen.getByRole('button', { name: /Who\s*1 traveler/ })).toBeTruthy()
})

it('passes adult and child counts from the traveler form to trip creation', () => {
  const onCreate = vi.fn()
  render(<NewTripModal open onClose={vi.fn()} onCreate={onCreate} />)

  fireEvent.change(screen.getByRole('textbox', { name: /Trip ideas or requests/ }), { target: { value: 'Gia đình đi Đà Lạt' } })
  fireEvent.click(screen.getByRole('button', { name: /Who/ }))
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Adults count' }), { target: { value: '1' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add children' }))
  fireEvent.click(screen.getByRole('button', { name: 'Add infants' }))
  fireEvent.click(screen.getByRole('button', { name: 'Add pets' }))
  fireEvent.click(screen.getByRole('button', { name: 'Update' }))
  fireEvent.click(screen.getByRole('button', { name: 'Start planning' }))

  expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ travelers: 2, adults: 1, children: 1, infants: 1, pets: 1 }))
})

it('ignores malformed saved draft data', () => {
  const key = sessionDraftKey('user', 'chat', 'first')
  sessionStorage.setItem(key, '{broken')
  const hook = renderHook(() => useSessionDraft(key, ''))
  expect(hook.result.current[0]).toBe('')
  act(() => hook.result.current[1]('Có thể tiếp tục nhập'))
  hook.unmount()
  const refreshed = renderHook(() => useSessionDraft(key, ''))
  expect(refreshed.result.current[0]).toBe('Có thể tiếp tục nhập')
})
