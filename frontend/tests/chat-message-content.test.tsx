import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { ChatItinerary } from '../src/features/chat/components/ChatItinerary'

afterEach(cleanup)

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
  const overview = screen.getByRole('region', { name: 'Chuyến đi hiện tại' })
  expect(within(overview).getByRole('heading', { name: 'Đà Lạt' })).toBeTruthy()
  expect(within(overview).getByText('3 ngày')).toBeTruthy()
  expect(within(overview).getByText('Thư giãn giữa thiên nhiên để giảm stress')).toBeTruthy()
  expect(within(container.querySelector('ol')!).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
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
