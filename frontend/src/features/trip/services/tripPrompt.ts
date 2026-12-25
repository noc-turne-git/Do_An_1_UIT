import type { NewTripInput } from '../components/NewTripModal'

export function buildTripPrompt(input: NewTripInput) {
  const travelerDetails = [
    `Số người lớn: ${input.adults ?? Math.max(1, input.travelers - (input.children ?? 0))}.`,
    `Số trẻ em: ${input.children ?? 0}.`,
    input.infants ? `Em bé dưới 2 tuổi: ${input.infants}.` : '',
    input.pets ? `Thú cưng: ${input.pets}.` : '',
  ].filter(Boolean).join('\n')

  return [
    'Lập lịch trình chuyến đi.',
    input.destination === 'Destination to be decided' ? '' : `Điểm đến: ${input.destination}.`,
    input.when === 'Dates flexible' ? '' : `Thời gian: ${input.when}.`,
    travelerDetails,
    input.budget === 'Any budget' ? '' : `Ngân sách: ${input.budget}.`,
    input.prompt,
  ].filter(Boolean).join('\n')
}
