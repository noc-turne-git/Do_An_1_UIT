import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { ChatItinerary } from '../src/features/chat/components/ChatItinerary'

afterEach(cleanup)

it('renders undated itinerary days and activities in saved chat messages', () => {
  render(<ChatItinerary content={[
    'Lịch trình chuyến đi',
    'Ngày 1 · chưa cung cấp',
    '• 09:00–10:00 · Tham quan tại Hồ Xuân Hương · Chi phí: Miễn phí',
    'Ngày 2 · chưa cung cấp',
    'Không có hoạt động được xếp lịch.',
  ].join('\n')} />)
  expect(screen.getByRole('region', { name: 'Ngày 1 · chưa cung cấp' })).toBeTruthy()
  expect(screen.getByRole('region', { name: 'Ngày 2 · chưa cung cấp' })).toBeTruthy()
  expect(screen.getByText('Hồ Xuân Hương')).toBeTruthy()
  expect(screen.getAllByText('chưa cung cấp')).toHaveLength(2)
})

it('formats the trip introduction and questions without rewriting the reply', () => {
  const { container } = render(<ChatItinerary content={[
    'Mình sẽ lên kế hoạch cho chuyến đi **Đà Lạt** mà bạn đã chọn nhé!',
    '',
    '📍 **Điểm đến:** Đà Lạt',
    '',
    '📅 **Thời gian:** 3 ngày',
    '',
    '🌿 **Sở thích:** Thư giãn giữa thiên nhiên để giảm stress',
    '',
    '1. Bạn dự định khởi hành ngày nào?',
    '2. Chuyến đi có bao nhiêu người lớn (tính cả bạn) và bao nhiêu trẻ em?',
    '3. Bạn muốn di chuyển bằng phương tiện nào?',
  ].join('\n')} />)

  expect(container.querySelector('strong')?.textContent).toBe('Đà Lạt')
  expect(container.querySelectorAll('p')).toHaveLength(4)
  expect(screen.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
    'Bạn dự định khởi hành ngày nào?',
    'Chuyến đi có bao nhiêu người lớn (tính cả bạn) và bao nhiêu trẻ em?',
    'Bạn muốn di chuyển bằng phương tiện nào?',
  ])
  expect(container.textContent).not.toContain('**')
})

it('keeps unsupported syntax, line breaks and HTML as text and preserves list numbering', () => {
  const { container } = render(<ChatItinerary content={'<img src=x onerror=alert(1)>\nDòng tiếp theo *chưa đóng\n\n4. Mục bốn\n\n5. Mục năm\n\nLời kết **chưa đóng'} />)
  expect(container.querySelector('img')).toBeNull()
  expect(container.querySelector('p')?.textContent).toBe('<img src=x onerror=alert(1)>\nDòng tiếp theo *chưa đóng')
  expect(screen.getByRole('list').getAttribute('start')).toBe('4')
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  expect(screen.getByText('Lời kết **chưa đóng')).toBeTruthy()
})
