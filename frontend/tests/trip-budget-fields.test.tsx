import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { TripBudgetFields } from '../src/features/trip/components/TripBudgetFields'

afterEach(cleanup)

it('restores the budget modal with VND input, per-person scope and spending priority', () => {
  const onSave = vi.fn()
  render(<TripBudgetFields budget="" onClose={vi.fn()} onSave={onSave} />)

  expect(screen.getByText('Set a budget for this trip')).toBeTruthy()
  expect(screen.getByText('VND')).toBeTruthy()
  expect(screen.getByRole('checkbox', { name: 'Chưa xác định' })).toBeTruthy()
  expect(screen.getByRole('radio', { name: /Cả nhóm/ })).toBeTruthy()
  expect(screen.getByRole('radio', { name: /Mỗi người/ })).toBeTruthy()
  expect(screen.getByRole('radio', { name: 'Ăn uống' })).toBeTruthy()

  fireEvent.change(screen.getByRole('textbox', { name: 'Ngân sách dự kiến' }), { target: { value: '3000000' } })
  expect((screen.getByRole('textbox', { name: 'Ngân sách dự kiến' }) as HTMLInputElement).value).toBe('3.000.000')
  fireEvent.click(screen.getByRole('radio', { name: /Mỗi người/ }))
  fireEvent.click(screen.getByRole('radio', { name: 'Ăn uống' }))
  fireEvent.click(screen.getByRole('button', { name: 'Update' }))

  expect(onSave).toHaveBeenCalledWith('3.000.000 VND · Mỗi người · Ưu tiên: Ăn uống')
})

it('can explicitly leave the amount unknown', () => {
  const onSave = vi.fn()
  render(<TripBudgetFields budget="" onClose={vi.fn()} onSave={onSave} />)
  fireEvent.click(screen.getByRole('button', { name: 'Update' }))
  expect(onSave).toHaveBeenCalledWith('Chưa xác định · Cả nhóm · Ưu tiên: Cân bằng')
})
