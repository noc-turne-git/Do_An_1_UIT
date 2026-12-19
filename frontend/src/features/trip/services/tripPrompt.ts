import type { NewTripInput } from '../components/NewTripModal'

export function buildTripPrompt(input: NewTripInput) {
  return [
    'Lập lịch trình chuyến đi.',
    input.destination === 'Destination to be decided' ? '' : `Điểm đến: ${input.destination}.`,
    input.when === 'Dates flexible' ? '' : `Thời gian: ${input.when}.`,
    `Số người: ${input.travelers}.`,
    input.budget === 'Any budget' ? '' : `Ngân sách: ${input.budget}.`,
    input.prompt,
  ].filter(Boolean).join('\n')
}
