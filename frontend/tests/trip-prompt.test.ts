import { expect, it } from 'vitest'
import { buildTripPrompt } from '../src/features/trip/services/tripPrompt'

it('keeps adult and child counts when building the chat prompt', () => {
  const prompt = buildTripPrompt({
    name: 'Da Lat trip',
    destination: 'Đà Lạt',
    when: 'Dates flexible',
    budget: 'Any budget',
    travelers: 2,
    adults: 1,
    children: 1,
    infants: 1,
    pets: 1,
    prompt: '',
  })

  expect(prompt).toContain('Số người lớn: 1.')
  expect(prompt).toContain('Số trẻ em: 1.')
  expect(prompt).toContain('Em bé dưới 2 tuổi: 1.')
  expect(prompt).toContain('Thú cưng: 1.')
  expect(prompt).not.toContain('Tổng số người: 2.')
  expect(prompt).not.toContain('Số người: 2.')
})
