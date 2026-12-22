import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { FavoriteConfirmationCard } from '../src/features/chat/components/FavoriteConfirmationCard'
import { favoriteCardsByMessage } from '../src/features/chat/services/favoriteInteraction'
import type { FavoriteCard } from '../src/features/chat/services/chatApi'

afterEach(cleanup)

function pending(): FavoriteCard {
  return { confirmation_id: 'issued-by-server', action: 'update', status: 'pending', revision: 4,
    place_name: 'Tea Garden', current_note: 'Old', proposed_note: 'New',
    expires_at: new Date(Date.now() + 60000).toISOString() }
}

it('shows both notes and sends the bound server ID for confirm and cancel', () => {
  const card = pending()
  const onAnswer = vi.fn()
  const { rerender } = render(<FavoriteConfirmationCard card={card} revision={4} disabled={false} onAnswer={onAnswer} />)
  expect(screen.getByText('Ghi chú hiện tại: Old')).toBeTruthy()
  expect(screen.getByText('Ghi chú mới: New')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Cập nhật' }))
  fireEvent.click(screen.getByRole('button', { name: 'Hủy' }))
  expect(onAnswer.mock.calls).toEqual([[card, 'confirm'], [card, 'cancel']])
  rerender(<FavoriteConfirmationCard card={card} revision={4} disabled onAnswer={onAnswer} />)
  fireEvent.click(screen.getByRole('button', { name: 'Cập nhật' }))
  expect(onAnswer).toHaveBeenCalledTimes(2)
})

it.each([
  ['confirmed', 'Đã xác nhận'], ['cancelled', 'Đã hủy'],
  ['expired', 'Đã hết hạn'], ['conflict', 'Thao tác không còn áp dụng được'],
] as const)('does not render actions for a %s card', (status, text) => {
  render(<FavoriteConfirmationCard card={{ ...pending(), status }} disabled={false} onAnswer={vi.fn()} />)
  expect(screen.getByRole('status').textContent).toBe(text)
  expect(screen.queryByRole('button')).toBeNull()
})

it('disables an issued card after its conversation revision changes', () => {
  render(<FavoriteConfirmationCard card={pending()} revision={5} disabled={false} onAnswer={vi.fn()} />)
  expect(screen.getByRole('status').textContent).toBe('Thao tác không còn áp dụng được')
  expect(screen.queryByRole('button')).toBeNull()
})

it('shows the resolution on the original card when both messages are visible', () => {
  const card = pending()
  const original = { message_id: 'original', role: 'assistant', conversation_id: 'chat',
    created_at: '', content: '', favorite_card: card } as const
  const resolved = { ...original, message_id: 'resolution', favorite_card: { ...card, status: 'confirmed' as const } }
  expect([...favoriteCardsByMessage([original, resolved])]).toEqual([['original', resolved.favorite_card]])
  expect([...favoriteCardsByMessage([resolved])]).toEqual([['resolution', resolved.favorite_card]])
})
