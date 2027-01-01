import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { ChatItinerary } from '../src/features/chat/components/ChatItinerary'

afterEach(cleanup)

it('keeps the place card when one reply also answers another question', () => {
  const { container } = render(<ChatItinerary content={[
    '**Thời tiết Đà Nẵng**', '- Trời mát, ít mưa.', '---',
    '## Thông tin địa điểm — Bảo tàng Điêu khắc Chăm', 'Khu vực — Đà Nẵng',
    'Thứ 3 — 08:00–17:00', 'Chủ nhật — 08:00–17:00', '---', 'Nội dung sau thẻ.',
  ].join('\n\n')} />)
  const card = container.querySelector<HTMLElement>('.chat-place-details')!
  expect(within(card).getByText('Bảo tàng Điêu khắc Chăm')).toBeTruthy()
  expect(card.querySelectorAll('.chat-place-schedule .chat-place-row')).toHaveLength(2)
  expect(card.textContent).not.toContain('Trời mát')
  expect(card.textContent).not.toContain('Nội dung sau thẻ')
})

it.each([
  ['Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, chưa gồm thời gian xếp hàng.'],
  ['Lịch chỉ tính đường bộ đến điểm tiếp cận, chưa bao gồm hành trình đi tàu. Áp dụng cho: Hòn Mun.',
    'Đường bộ đến ga cáp treo. Thời gian tham quan đã gồm cáp treo hai chiều, chưa gồm thời gian xếp hàng. Áp dụng cho: Bà Nà.'],
])('keeps the schedule card when its notes mention a cable car', (...notes) => {
  render(<ChatItinerary content="Lịch của bạn đây." itineraryDisplay={[
    'Lịch trình chuyến đi', 'Ngày 1 · 20/01/2027', '• 09:00–13:00 · Tham quan tại Bà Nà · Chi phí: 1.000 VND', ...notes,
  ].join('\n')} />)
  const card = screen.getByRole('region', { name: 'Lịch trình chuyến đi' })
  for (const note of notes) expect(within(card).getByText(note)).toBeTruthy()
  expect(screen.getByText('Lịch của bạn đây.')).toBeTruthy()
})

it('renders undated itinerary days and activities in saved chat messages', () => {
  const savedDisplay = [
    'Lịch trình chuyến đi',
    'Ngày 1 · chưa cung cấp',
    '• 09:00–10:00 · Tham quan tại Hồ Xuân Hương · Chi phí: Miễn phí',
    'Ngày 2 · chưa cung cấp',
    'Không có hoạt động được xếp lịch.',
    'Lịch chỉ tính đường bộ đến điểm tiếp cận, chưa bao gồm hành trình đi tàu.',
    'Một số chặng dùng ước tính từ khoảng cách đường chim bay.',
  ].join('\n')
  render(<ChatItinerary content={savedDisplay} itineraryDisplay={savedDisplay} />)
  expect(screen.getByRole('region', { name: 'Ngày 1 · chưa cung cấp' })).toBeTruthy()
  expect(screen.getByRole('region', { name: 'Ngày 2 · chưa cung cấp' })).toBeTruthy()
  expect(screen.getByText('Hồ Xuân Hương')).toBeTruthy()
  expect(screen.getAllByText('chưa cung cấp')).toHaveLength(2)
  expect(screen.getByText(/điểm tiếp cận/)).toBeTruthy()
  expect(screen.getByText(/khoảng cách đường chim bay/)).toBeTruthy()
})

it('reads an itinerary from the message content only when the caller allows it', () => {
  render(<ChatItinerary allowItineraryFromContent content={[
    'Lịch trình chuyến đi',
    'Ngày 1 · chưa cung cấp',
    '• 09:00–10:00 · Tham quan tại Hồ Xuân Hương · Chi phí: Miễn phí',
    'Ngày 2 · chưa cung cấp',
    'Không có hoạt động được xếp lịch.',
  ].join('\n')} />)
  expect(screen.getByRole('region', { name: 'Ngày 1 · chưa cung cấp' })).toBeTruthy()
  expect(screen.getByRole('region', { name: 'Ngày 2 · chưa cung cấp' })).toBeTruthy()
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
  expect(screen.queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  expect(screen.getByText('Thời gian:').parentElement?.textContent).toContain('3 ngày')
  expect(screen.getByText('Sở thích:').parentElement?.textContent).toContain('Thư giãn giữa thiên nhiên để giảm stress')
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

it('updates saved place replies while retaining hours, price links and missing data', () => {
  const { container } = render(<ChatItinerary content={[
    'Địa điểm — Địa điểm fixture',
    'Khu vực catalog — da_lat',
    'Trạng thái trong catalog — đang hoạt động theo hồ sơ.',
    'Xác minh giờ mở cửa — chưa xác minh.',
    'Múi giờ đã lưu — Asia/Ho_Chi_Minh.',
    'Thứ 2 — 09:00–17:00',
    'Chủ nhật — đóng theo lịch lưu',
    'Ngoại lệ 01/01/2027 — 10:00–15:00 (ngày lễ)',
    'Catalog chưa có đủ dữ liệu về giá nguồn.',
    'Nguồn giá — https://example.com/prices',
    'Nguồn bản ghi — csv.',
    'Mốc xác minh bản ghi — 2026-12-21T00:00:00+00:00.',
  ].join('\n\n')} />)

  expect(screen.getByRole('heading', { name: 'Địa điểm fixture' })).toBeTruthy()
  expect(screen.getByText('Đà Lạt')).toBeTruthy()
  expect(screen.queryByText('da_lat')).toBeNull()
  expect(screen.getByText('chưa xác minh.')).toBeTruthy()
  expect(screen.getByText('giờ Việt Nam.')).toBeTruthy()
  const schedule = container.querySelector('.chat-place-schedule')!
  expect(within(schedule).getByRole('heading', { name: 'Giờ mở cửa' })).toBeTruthy()
  expect(within(schedule).getByText('09:00–17:00')).toBeTruthy()
  expect(within(schedule).getByText('đóng theo lịch lưu')).toBeTruthy()
  expect(within(schedule).getByText('10:00–15:00 (ngày lễ)')).toBeTruthy()
  expect(screen.getByText('Mình chưa có đủ thông tin về giá.')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'example.com' }).getAttribute('href')).toBe('https://example.com/prices')
  expect(container.textContent).not.toMatch(/catalog|nguồn bản ghi|csv/i)
  expect(screen.getByText('2026-12-21T00:00:00+00:00.')).toBeTruthy()
  expect(screen.queryByRole('region', { name: 'Chuyến đi hiện tại' })).toBeNull()
  expect(screen.queryByRole('region', { name: 'Lịch trình chuyến đi' })).toBeNull()
})

it('formats new place replies without requiring a record source', () => {
  const { container } = render(<ChatItinerary content={[
    '## Thông tin địa điểm — Thác Datanla',
    'Khu vực — Đà Lạt',
    'Thứ 2 — 07:00–17:00',
    'Xác minh lịch mở cửa — chưa có thông tin xác minh.',
    'Mình chưa xác nhận được địa điểm có đang mở cửa ngay lúc này.',
  ].join('\n\n')} />)

  expect(screen.getByRole('heading', { name: 'Thác Datanla' })).toBeTruthy()
  expect(screen.getByText('Đà Lạt')).toBeTruthy()
  expect(container.querySelector('.chat-place-schedule')?.textContent).toContain('07:00–17:00')
  expect(screen.getByText('Mình chưa xác nhận được địa điểm có đang mở cửa ngay lúc này.')).toBeTruthy()
})

it('formats catalog prices and puts their sources on separate lines in one row', () => {
  render(<ChatItinerary content={[
    '## Thông tin địa điểm — Ngũ Hành Sơn',
    'Giá tham khảo — 40,000–80,000 VND · VND_PER_PERSON_VISIT · ước tính.',
    'Phạm vi giá — managed_nature_admission.',
    'Điều kiện giá — Một lượt tham quan cơ bản cho người lớn..',
    'Mốc dữ liệu giá — 2026-12-11T23:31:00+07:00.',
    'Nguồn giá — https://example.com/tourism/admission',
    'Nguồn giá — https://example.org/city/ticket-prices',
    'Mình chưa tính tổng chi phí cho cả nhóm.',
  ].join('\n\n')} />)

  expect(screen.getByText('40.000–80.000 ₫/người/lượt (ước tính)')).toBeTruthy()
  expect(screen.getByText('Một lượt tham quan cơ bản cho người lớn.')).toBeTruthy()
  expect(screen.getByText('23:31, 11/12/2026')).toBeTruthy()
  expect(screen.queryByText('Phạm vi giá')).toBeNull()
  expect(screen.queryByText('Mình chưa tính tổng chi phí cho cả nhóm.')).toBeNull()
  const sources = screen.getByText('Nguồn giá').closest('.chat-place-row')!
  expect(sources.querySelectorAll('br')).toHaveLength(1)
  expect(within(sources).getByRole('link', { name: 'example.com' }).getAttribute('href')).toBe('https://example.com/tourism/admission')
  expect(within(sources).getByRole('link', { name: 'example.org' }).getAttribute('href')).toBe('https://example.org/city/ticket-prices')
})

it('keeps ordinary replies with a place label in Markdown', () => {
  render(<ChatItinerary content={'Địa điểm — **Đà Lạt**\n\nThứ 2 — ngày khởi hành.'} />)

  expect(screen.getByText('Đà Lạt').tagName).toBe('STRONG')
  expect(screen.getByText('Thứ 2 — ngày khởi hành.')).toBeTruthy()
})

it('shows the direct answer below the existing place card', () => {
  const { container } = render(<ChatItinerary content={[
    '## Thông tin địa điểm — Bảo tàng Điêu khắc Chăm',
    'Khu vực — Đà Nẵng',
    'Thứ 3 — 08:00–17:00',
    '---',
    'Thứ Hai — lịch hiện có chưa ghi giờ mở cửa.',
  ].join('\n\n')} />)

  const card = container.querySelector('.chat-place-details')!
  expect(within(card).getByText('08:00–17:00')).toBeTruthy()
  expect(card.nextElementSibling?.textContent).toBe('Thứ Hai — lịch hiện có chưa ghi giờ mở cửa.')
  expect(container.querySelector('hr')).toBeNull()
})

it('formats all three place details in a batch and keeps the direct answer below them', () => {
  const { container } = render(<ChatItinerary content={[
    '## Thông tin địa điểm — Hồ Xuân Hương',
    'Thứ 2 — 00:00–23:59',
    '---',
    '## Thông tin địa điểm — Hồ Tuyền Lâm',
    'Thứ 2 — 06:00–18:00',
    '---',
    '## Thông tin địa điểm — Thác Datanla',
    'Thứ 2 — 07:00–17:00',
    '---',
    'Đây là giờ mở cửa theo lịch hiện có.',
  ].join('\n\n')} />)

  const cards = container.querySelectorAll('.chat-place-details')
  expect(Array.from(cards, (card) => card.querySelector('h2')?.textContent)).toEqual([
    'Hồ Xuân Hương', 'Hồ Tuyền Lâm', 'Thác Datanla',
  ])
  expect(Array.from(cards, (card) => card.querySelector('.chat-place-schedule .chat-place-value')?.textContent))
    .toEqual(['00:00–23:59', '06:00–18:00', '07:00–17:00'])
  expect(cards[2].nextElementSibling?.textContent).toBe('Đây là giờ mở cửa theo lịch hiện có.')
})

it('formats successful place lookups after and between unsuccessful lookups', () => {
  const { container } = render(<ChatItinerary content={[
    '## Mục 1',
    'Mình chưa tìm thấy địa điểm này.',
    '---',
    '## Thông tin địa điểm — Vườn A',
    'Khu vực — Đà Lạt',
    '---',
    '## Mục 3',
    'Bạn cho mình biết khu vực cụ thể nhé.',
    '---',
    '## Thông tin địa điểm — Vườn B',
    'Khu vực — Đà Lạt',
  ].join('\n\n')} />)

  const cards = container.querySelectorAll('.chat-place-details')
  expect(Array.from(cards, (card) => card.querySelector('h2')?.textContent)).toEqual(['Vườn A', 'Vườn B'])
  expect(screen.getByText('Mình chưa tìm thấy địa điểm này.').closest('.chat-place-details')).toBeNull()
  expect(screen.getByText('Bạn cho mình biết khu vực cụ thể nhé.').closest('.chat-place-details')).toBeNull()
})

it('shows each audience fare as its own row', () => {
  const { container } = render(<ChatItinerary content={['## Ước tính chi phí', '### VinWonders Nha Trang',
    'Thành tiền — 2.900.000đ', 'Người lớn — 1.050.000đ × 2 = 2.100.000đ', 'Trẻ em — 800.000đ × 1 = 800.000đ'].join('\n\n')} />)
  expect([...container.querySelectorAll('.chat-place-row')].slice(-3).map((row) =>
    [...row.children].map((cell) => cell.textContent))).toEqual([
    ['Thành tiền', '2.900.000đ'],
    ['Người lớn', '1.050.000đ × 2 = 2.100.000đ'],
    ['Trẻ em', '800.000đ × 1 = 800.000đ'],
  ])
})

it('shows each place of a cost estimate in a place details card', () => {
  const source = 'https://www.flydalat.com/post/tong-hop-dia-diem-du-lich-da-lat'
  const { container } = render(<ChatItinerary content={[
    '## Ước tính chi phí',
    '### Dinh I', 'Thành tiền — 270.000đ', 'Cách tính — 90.000đ/người/lượt × 3 người', 'Loại giá — ước tính.',
    'Mốc dữ liệu giá — 2026-12-11T23:31:00+07:00.', `Nguồn giá — ${source}`,
    '### Thác Pongour', 'Mình chưa có giá dùng được của địa điểm này.',
    '---', 'Vậy tổng chi phí là khoảng 390.000đ cho 3 người lớn — bạn vừa cung cấp.', 'Bạn có muốn mình tìm giá tham khảo trên web không?',
  ].join('\n\n')} />)

  const cards = [...container.querySelectorAll('.chat-place-details')]
  expect(cards.map((card) => card.querySelector('.chat-place-name')?.textContent)).toEqual(['Dinh I', 'Thác Pongour'])
  expect([...cards[0].querySelectorAll('.chat-place-row')].map((row) =>
    [...row.children].map((cell) => cell.textContent))).toEqual([
    ['Thành tiền', '270.000đ'],
    ['Cách tính', '90.000đ/người/lượt × 3 người'],
    ['Loại giá', 'ước tính.'],
    ['Ghi nhận giá', '23:31, 11/12/2026'],
    ['Nguồn giá', 'www.flydalat.com'],
  ])
  expect(cards[0].querySelector('a')?.getAttribute('href')).toBe(source)
  expect(cards[1].querySelector('.chat-place-note')?.textContent).toBe('Mình chưa có giá dùng được của địa điểm này.')
  expect(screen.queryByText('Ước tính chi phí')).toBeNull()
  expect(screen.getByText('Vậy tổng chi phí là khoảng 390.000đ cho 3 người lớn — bạn vừa cung cấp.').closest('.chat-place-details')).toBeNull()
  expect(screen.getByText(/tìm giá tham khảo trên web/).closest('.chat-place-details')).toBeNull()
})
