import type { Element, Root } from 'hast'

const separator = ' — '
const placeTitle = 'Thông tin địa điểm'
const costTitle = 'Ước tính chi phí'
const scheduleLabel = /^(?:Thứ [2-7]|Chủ nhật|Ngoại lệ \d{2}\/\d{2}\/\d{4})$/
const priceUnits = new Map([
  ['VND_PER_PERSON_VISIT', '/người/lượt'],
  ['VND_PER_PERSON_MEAL', '/người/bữa'],
  ['VND_PER_PERSON_NIGHT', '/người/đêm'],
  ['VND_PER_PERSON_DRINK', '/người/đồ uống'],
  ['VND_PER_PERSON_SNACK', '/người/phần ăn nhẹ'],
  ['VND_PER_PERSON_TOUR', '/người/tour'],
  ['VND_PER_PERSON_ROUND_TRIP', '/người/khứ hồi'],
  ['VND_PER_PERSON_MONUMENT', '/người/điểm tham quan'],
  ['VND_PER_PERSON_BOAT_TRIP', '/người/chuyến thuyền'],
  ['VND_PER_ROOM_NIGHT', '/phòng/đêm'],
  ['ROOM_NIGHT', '/phòng/đêm'],
  ['VND_PER_GROUP_VISIT', '/nhóm/lượt'],
  ['VND_FREE', ''],
])

const savedLabels: Readonly<Record<string, string>> = {
  'Khu vực catalog': 'Khu vực',
  'Giá catalog': 'Giá tham khảo',
  'Ảnh catalog': 'Ảnh',
  'Xác minh giờ mở cửa': 'Xác minh lịch mở cửa',
  'Múi giờ đã lưu': 'Múi giờ',
  'Mốc xác minh bản ghi': 'Lần kiểm tra thông tin gần nhất',
}

const savedNotes: Readonly<Record<string, string>> = {
  'Catalog chưa ghi múi giờ của lịch này.': 'Mình chưa có thông tin về múi giờ của lịch này.',
  'Catalog chưa có lịch ngoại lệ hoặc ngày lễ.': 'Mình chưa có giờ mở cửa riêng cho ngày lễ hoặc các ngày đặc biệt.',
  'Lịch trong catalog chưa xác nhận địa điểm có đang mở tại thời điểm này.':
    'Mình chưa xác nhận được địa điểm có đang mở cửa ngay lúc này.',
}

function firstText(node?: Root['children'][number], tagName = 'p') {
  if (node?.type === 'element' && node.tagName === tagName && node.children[0]?.type === 'text') {
    return node.children[0].value
  }
  return ''
}

function displaySavedValue(label: string, value: string) {
  if (label === 'Múi giờ đã lưu' && value === 'Asia/Ho_Chi_Minh.') return 'giờ Việt Nam.'
  if (label === 'Đặt trước') return value.replace(/ theo catalog\.$/, ' theo thông tin mình có.')
  if (label === 'Điều kiện giá' && value === 'catalog chưa có chi tiết điều kiện.') return 'chưa có thông tin cụ thể.'
  if (label === 'Thời lượng tham quan' && value === 'catalog chỉ có thời lượng mặc định để lập lịch.') {
    return 'mình chưa có thời lượng tham quan riêng cho địa điểm này.'
  }
  if (label === 'Xác minh giờ mở cửa' && value === 'chưa có trạng thái xác minh.') return 'chưa có thông tin xác minh.'
  return value
}

function displayPriceValue(label: string, value: string) {
  if (label === 'Điều kiện giá') return value.replace(/(?<!\.)\.\.$/, '.')
  if (label === 'Giá tham khảo') {
    const [amount, unit, status, ...rest] = value.split(' · ')
    if (!unit || !status || rest.length) return value
    if (amount === 'chưa có số tiền') return 'Chưa có thông tin giá.'
    if (status === 'miễn phí đã xác minh.') return 'Miễn phí (đã xác minh)'
    if (status === 'ước tính miễn phí.') return 'Miễn phí (ước tính)'
    const displayAmount = amount.replace(/\d[\d,]*(?:\.\d+)?/g, (number) =>
      number.replace(/[,.]/g, (mark) => mark === ',' ? '.' : ','),
    ).replace(/ VND$/, ' ₫')
    const priceUnit = priceUnits.get(unit)
    const unitLabel = priceUnit ?? ' (chưa rõ đơn vị tính)'
    const statusLabel = status.replace(/\.$/, '').replace(/^giá /, '')
    return `${displayAmount}${unitLabel} (${statusLabel})`
  }
  if (label === 'Mốc dữ liệu giá') {
    const date = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?\.?$/.exec(value)
    if (!date) return value
    const [, year, month, day, time, offset] = date
    const displayDate = `${day}/${month}/${year}`
    if (!time) return displayDate
    const zone = offset && offset !== '+07:00' ? ` (UTC${offset === 'Z' ? '' : offset})` : ''
    return `${time}, ${displayDate}${zone}`
  }
  return value
}

function shortenPriceSource(node: Element['children'][number]): Element['children'][number] {
  if (node.type !== 'element' || node.tagName !== 'a' || node.children.length !== 1) return node
  const [label] = node.children
  const { href } = node.properties
  if (typeof href !== 'string' || label.type !== 'text' || label.value !== href
    || !/^https?:\/\//i.test(href) || !URL.canParse(href)) return node
  return { ...node, properties: { ...node.properties, title: href }, children: [{
    type: 'text', value: new URL(href).hostname,
  }] }
}

function displaySavedNote(start: string) {
  const missing = 'Catalog chưa có đủ dữ liệu về '
  if (start.startsWith(missing)) {
    return 'Mình chưa có đủ thông tin về ' + start.slice(missing.length).replace(/giá nguồn(?=[,.])/g, 'giá')
  }
  return savedNotes[start]
}

function classedElement(tagName: string, className: string, children: Element['children']): Element {
  return { type: 'element', tagName, properties: { className: [className] }, children }
}

function renderPlaceCard(cardBlocks: Root['children'], saved: boolean) {
  const details = classedElement('section', 'chat-place-details', [])
  let schedule: Element | undefined
  let priceSources: Element | undefined

  for (const [index, block] of cardBlocks.entries()) {
    if (block.type === 'doctype') continue
    const start = firstText(block, index === 0 && !saved ? 'h2' : 'p')
    if (start === 'Mình chưa tính tổng chi phí cho cả nhóm.'
      || start === 'Phần tính tổng cho cả đoàn chưa khả dụng trong tra cứu chi tiết.') continue
    const split = start.indexOf(separator)
    if (split < 0 || block.type !== 'element') {
      schedule = undefined
      const note = saved ? displaySavedNote(start) : undefined
      details.children.push(classedElement('div', 'chat-place-note', [
        note && block.type === 'element' ? { ...block, children: [{ type: 'text', value: note }, ...block.children.slice(1)] } : block,
      ]))
      continue
    }

    const label = start.slice(0, split)
    if (label === 'Phạm vi giá') continue
    if (saved && (label === 'Trạng thái trong catalog' || label === 'Nguồn bản ghi')) continue
    const rawValue = start.slice(split + separator.length)
    let displayLabel = index === 0 ? 'Địa điểm' : saved ? savedLabels[label] ?? label : label
    let displayValue = saved ? displaySavedValue(label, rawValue) : rawValue
    if (block.children.length === 1) displayValue = displayPriceValue(displayLabel, displayValue)
    if (displayLabel === 'Mốc dữ liệu giá') displayLabel = 'Ghi nhận giá'
    if (displayLabel === 'Khu vực' && block.children.length === 1
      && /^(?:da[_ -]?lat|đà\s+lạt)$/i.test(rawValue.normalize('NFC').trim())) {
      displayValue = 'Đà Lạt'
    }
    const value = [{ type: 'text' as const, value: displayValue }, ...block.children.slice(1)]
    const labelNode = classedElement('span', 'chat-place-label', [{ type: 'text', value: displayLabel }])
    if (index === 0) {
      details.children.push(classedElement('header', 'chat-place-header', [
        labelNode, classedElement('h2', 'chat-place-name', value),
      ]))
      continue
    }

    if (label === 'Nguồn giá') {
      schedule = undefined
      if (!priceSources) {
        priceSources = classedElement('span', 'chat-place-value', [])
        details.children.push(classedElement('p', 'chat-place-row', [labelNode, priceSources]))
      } else {
        priceSources.children.push({ type: 'element', tagName: 'br', properties: {}, children: [] })
      }
      priceSources.children.push(...value.map(shortenPriceSource))
      continue
    }

    const row = classedElement('p', 'chat-place-row', [
      labelNode, classedElement('span', 'chat-place-value', value),
    ])
    if (scheduleLabel.test(label)) {
      if (!schedule) {
        schedule = classedElement('div', 'chat-place-schedule', [
          classedElement('h3', 'chat-place-schedule-title', [{ type: 'text', value: 'Giờ mở cửa' }]),
        ])
        details.children.push(schedule)
      }
      schedule.children.push(row)
    } else {
      schedule = undefined
      details.children.push(row)
    }
  }
  return details
}

// Each "### place" block of a cost estimate uses the same card as place details.
// The title and any lines above the first card are not shown; the total is the closing sentence after the cards.
function renderCostCards(fullSection: Root['children']) {
  const children: Root['children'] = []
  const firstCard = fullSection.findIndex((node) => node.type === 'element' && node.tagName === 'h3')
  const section = firstCard > 0 ? fullSection.slice(firstCard) : fullSection
  let index = 0
  while (index < section.length) {
    const heading = section[index]
    if (heading.type !== 'element' || heading.tagName !== 'h3') {
      children.push(heading)
      index++
      continue
    }
    let end = index + 1
    while (end < section.length) {
      const next = section[end]
      if (next.type === 'element' && /^h[1-3]$/.test(next.tagName)) break
      end++
    }
    const title: Element = { ...heading, tagName: 'h2', children: [
      { type: 'text', value: 'Địa điểm' + separator }, ...heading.children,
    ] }
    children.push(renderPlaceCard([title, ...section.slice(index + 1, end)], false))
    index = end
  }
  return children
}

export function formatPlaceDetails() {
  return (tree: Root) => {
    const blocks = tree.children.filter((node) => node.type !== 'text' || node.value.trim())
    const source = firstText(blocks.at(-1)).startsWith('Mốc xác minh bản ghi — ')
      ? blocks.at(-2) : blocks.at(-1)
    const saved = firstText(blocks[0]).startsWith('Địa điểm — ')
      && firstText(source).startsWith('Nguồn bản ghi — ')
    if (saved) {
      tree.children = [renderPlaceCard(blocks, true)]
      return
    }

    const children: Root['children'] = []
    let sectionStart = 0
    let hasPlaceCard = false
    for (let index = 0; index <= blocks.length; index++) {
      const block = blocks[index]
      if (block && (block.type !== 'element' || block.tagName !== 'hr')) continue

      const section = blocks.slice(sectionStart, index)
      if (firstText(section[0], 'h2').startsWith(placeTitle + separator)) {
        children.push(renderPlaceCard(section, false))
        hasPlaceCard = true
      } else if (firstText(section[0], 'h2') === costTitle) {
        children.push(...renderCostCards(section))
        if (block) children.push(block)
        hasPlaceCard = true
      } else {
        children.push(...section)
        if (block) children.push(block)
      }
      sectionStart = index + 1
    }
    if (hasPlaceCard) tree.children = children
  }
}
