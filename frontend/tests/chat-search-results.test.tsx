import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatSearchResults } from '../src/features/chat/components/ChatSearchResults'
import type { SearchPresentation } from '../src/features/chat/services/chatApi'

vi.mock('../src/features/place/components/PlaceDetailPanel', () => ({
  PlaceDetailPanel: ({ selection, onClose }: { selection: { placeId: string; name: string }; onClose: () => void }) =>
    <div role="dialog" aria-label={selection.name} data-place-id={selection.placeId}><button onClick={onClose}>Đóng</button></div>,
}))
afterEach(cleanup)

function fixture(): SearchPresentation {
  return { text: 'Kết quả đầy đủ', introduction: 'Mình tìm được 1 địa điểm', conclusion: 'Bạn muốn nâng mức giá lên **80.000đ** không?',
    items: [{ price_label: '30.000–60.000đ/người (ước tính)', category_label: 'Quán cà phê', distance_km: .45,
      place: { place_id: 'cafe-1', name: 'Cafe Đà Lạt', address: 'Đường Hoa, Đà Lạt', description: 'Không gian bên đồi.',
        rating: 4.5, rating_count: 120, business_status: null,
        photos: [{ url: 'https://example.org/cafe.jpg', attributions: ['Tác giả'] }] } }] }
}

it('shows photo, price, address, rating, distance and opens details for the exact catalog ID', () => {
  render(<ChatSearchResults results={fixture()} />)
  expect(screen.getByAltText('Cafe Đà Lạt').getAttribute('src')).toBe('https://example.org/cafe.jpg')
  expect(screen.getByText('Ảnh: Tác giả')).toBeTruthy()
  expect(screen.getByText('30.000–60.000đ/người (ước tính)')).toBeTruthy()
  expect(screen.getByText('Đường Hoa, Đà Lạt')).toBeTruthy()
  expect(screen.getByText('4.5/5 (120)')).toBeTruthy()
  expect(screen.getByText(/450 m/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Xem chi tiết Cafe Đà Lạt' }))
  expect(screen.getByRole('dialog').getAttribute('data-place-id')).toBe('cafe-1')
  fireEvent.click(screen.getByRole('button', { name: 'Đóng' }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.getByText('80.000đ')).toBeTruthy()
})

it('keeps sparse and broken-photo cards usable without inserting sample facts', () => {
  const data = fixture()
  data.items[0].place.rating = null
  data.items[0].place.address = null
  data.items[0].price_label = 'chưa có giá'
  const { container, rerender } = render(<ChatSearchResults results={data} />)
  fireEvent.error(screen.getByAltText('Cafe Đà Lạt'))
  expect(container.querySelector('img')).toBeNull()
  expect(screen.getByRole('img', { name: 'Chưa có ảnh Cafe Đà Lạt' })).toBeTruthy()
  expect(screen.getByText('chưa có giá')).toBeTruthy()
  expect(screen.queryByText(/4.5/)).toBeNull()
  data.items[0].place.photos = [{ url: 'javascript:alert(1)' }]
  rerender(<ChatSearchResults results={data} />)
  expect(container.querySelector('img')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Xem chi tiết Cafe Đà Lạt' }))
  expect(screen.getByRole('dialog')).toBeTruthy()
})

it('renders an empty search suggestion and keeps complete results free of follow-up prompts', () => {
  const data = fixture()
  data.items = []
  const { rerender } = render(<ChatSearchResults results={data} />)
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.getByText('80.000đ')).toBeTruthy()
  const complete = fixture()
  complete.conclusion = ''
  rerender(<ChatSearchResults results={complete} />)
  expect(screen.queryByText('80.000đ')).toBeNull()
  expect(screen.getByRole('button', { name: 'Xem chi tiết Cafe Đà Lạt' })).toBeTruthy()
})
