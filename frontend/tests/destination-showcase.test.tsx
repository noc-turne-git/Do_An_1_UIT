import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatDestinationShowcase } from '../src/features/chat/components/ChatDestinationShowcase'
import type { ChatQuestion, DestinationShowcase } from '../src/features/chat/services/chatApi'

vi.mock('../src/features/place/components/PlaceDetailPanel', () => ({
  PlaceDetailPanel: ({ selection, onClose }: { selection: { name: string }; onClose: () => void }) =>
    <div role="dialog" aria-label={selection.name}><button onClick={onClose}>Đóng</button></div>,
}))
afterEach(cleanup)

function fixture(): DestinationShowcase {
  return {
    question_id: 'q1', episode_id: 'e1', generated_at: '2026-12-28T00:00:00Z',
    window_start: '2026-12-28', window_end: '2027-01-26', window_kind: 'reference', cities: { da_nang: 'Đà Nẵng' },
    content: {
      introduction: 'Một chuyến đi dành cho bạn.',
      destinations: [{ area_id: 'da_nang', headline: 'Biển xanh và những đêm ven sông',
        description: 'Thưởng thức không gian biển.', why_it_fits: 'Hợp sở thích chụp ảnh.',
        highlights: [{ place_id: 'my-khe', experience: 'Tản bộ và chụp ảnh bên biển.' }],
        events: [{ source_id: 'official', name: 'Lễ hội năm mới', start_date: '2026-12-30', end_date: '2027-01-03',
          location: 'Bạch Đằng', experience: 'Khám phá không gian văn hóa.', evidence: 'Lịch sự kiện', image_index: 0 }],
        considerations: 'Chi phí cần cân đối.' }],
      comparison: [], recommendation: 'Bạn có thể cân nhắc Đà Nẵng.', follow_up_question: 'Bạn muốn tìm hiểu thêm điều gì?',
    },
    places: [{ place_id: 'my-khe', name: 'Biển Mỹ Khê', area_id: 'da_nang', address: 'Đà Nẵng',
      description: 'Bãi biển', category: 'beach', rating: 4.5, price: null,
      photos: [{ url: 'https://example.org/my-khe.jpg', attributions: ['Tác giả ảnh'] }] }],
    sources: [{ source_id: 'official', area_id: 'da_nang', title: 'Cổng du lịch', url: 'https://example.org/event',
      excerpt: 'Lịch sự kiện', retrieved_at: '2026-12-28T00:00:00Z',
      images: [{ url: 'https://example.org/poster.jpg', description: 'Poster lễ hội' }] }], warnings: [],
  }
}

const question: ChatQuestion = { question_id: 'q1', episode_id: 'e1', status: 'open', kind: 'destination_choice',
  question: 'Chọn điểm đến?', fields: ['destination.city'], options: [{ option_id: 'da_nang', city: 'Đà Nẵng', rank: 1 }] }

it('shows catalog photos, sourced events, reference dates, details and the original choice', () => {
  const onSelect = vi.fn()
  render(<ChatDestinationShowcase showcase={fixture()} question={question} disabled={false} onSelect={onSelect} />)
  expect(screen.getByText(/chưa gắn với ngày đi của bạn/)).toBeTruthy()
  expect(screen.getByText('30/12/2026–03/01/2027 · Bạch Đằng')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Cổng du lịch' }).getAttribute('href')).toBe('https://example.org/event')
  expect(screen.getByAltText('Lễ hội năm mới').getAttribute('src')).toContain('poster.jpg')
  expect(onSelect).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Xem Biển Mỹ Khê' }))
  expect(screen.getByRole('dialog', { name: 'Biển Mỹ Khê' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Đóng' }))
  fireEvent.click(screen.getByRole('button', { name: 'Chọn Đà Nẵng' }))
  expect(onSelect).toHaveBeenCalledWith(question.options[0])
})

it('preserves historical cards and removes selection from a superseded question', () => {
  const data = JSON.parse(JSON.stringify(fixture())) as DestinationShowcase
  const onSelect = vi.fn()
  render(<ChatDestinationShowcase showcase={data} question={{ ...question, question_id: 'q2' }} disabled={false} onSelect={onSelect} />)
  expect(screen.getByText('Biển xanh và những đêm ven sông')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Chọn Đà Nẵng' })).toBeNull()
  expect(onSelect).not.toHaveBeenCalled()
})

it('handles broken or missing photos and absent events while keeping the card usable', () => {
  const data = fixture()
  data.content.destinations[0].events = []
  const { container } = render(<ChatDestinationShowcase showcase={data} question={question} disabled onSelect={vi.fn()} />)
  container.querySelectorAll('img').forEach((img) => fireEvent.error(img))
  expect(container.querySelectorAll('img')).toHaveLength(0)
  expect(screen.getByText('Chưa tìm được sự kiện có lịch xác nhận trong khoảng này.')).toBeTruthy()
  expect((screen.getByRole('button', { name: 'Chọn Đà Nẵng' }) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.getByText('Biển Mỹ Khê')).toBeTruthy()
})

it('never creates an external link or loads an image from an unsafe source URL', () => {
  const data = fixture()
  data.sources[0].url = 'javascript:alert(1)'
  data.sources[0].images[0].url = 'javascript:alert(1)'
  const { container } = render(<ChatDestinationShowcase showcase={data} disabled={false} onSelect={vi.fn()} />)
  expect(screen.queryByRole('link')).toBeNull()
  expect(within(screen.getByRole('region', { name: 'Gợi ý trải nghiệm điểm đến' })).getByText('Lễ hội năm mới')).toBeTruthy()
  expect(container.querySelector('[src^="javascript:"]')).toBeNull()
})
