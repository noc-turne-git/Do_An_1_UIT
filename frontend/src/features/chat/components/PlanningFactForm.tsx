import type { ChatQuestion, PlanningAction } from '../services/chatApi'

type Props = {
  question: NonNullable<ChatQuestion['interaction']>
  disabled: boolean
  submit: (label: string, action: PlanningAction) => void
}

const gardenScope = 'scenic_garden_admission'
const gardenTicketLabel = 'Vé tham quan cơ bản'
const useGardenTicket = 'Dùng vé tham quan cơ bản'

export function asksForBasicGardenTicket(question: Props['question']) {
  const { evidence, fields, issue } = question
  const scopes = evidence.service_scopes
  return issue === 'PRICE_FACTS' && Array.isArray(scopes) && scopes.length === 1 && scopes[0] === gardenScope
    && fields.includes('service_scope') && fields.every((field) => field === 'service_scope' || field === 'rate_index')
    && (!Array.isArray(evidence.rate_indexes) || evidence.rate_indexes.length === 0)
}

const serviceLabels: Record<string, string> = {
  [gardenScope]: gardenTicketLabel,
  admission: 'Vé vào cửa',
  museum_admission: 'Vé vào bảo tàng',
  basic_park_admission: 'Vé vào công viên',
  basic_heritage_admission: 'Vé tham quan di sản',
  private_boat: 'Thuê thuyền riêng',
  shared_boat_experience: 'Đi thuyền ghép',
  main_dish_meal: 'Bữa ăn với món chính',
  shared_dish_meal: 'Bữa ăn gọi món dùng chung',
  shared_seafood_meal: 'Bữa hải sản dùng chung',
}

const calculationFields: Record<string, { label: string; type: 'number' | 'text' | 'boolean' }> = {
  actual_riders: { label: 'Số khách trên thuyền', type: 'number' },
  actual_riders_on_boat: { label: 'Số khách thực tế trên thuyền', type: 'number' },
  boat_capacity: { label: 'Sức chứa mỗi thuyền', type: 'number' },
  boat_count: { label: 'Số thuyền', type: 'number' },
  selected_paid_monuments: { label: 'Số di tích mua vé riêng', type: 'number' },
  booking_total_vnd: { label: 'Tổng chi phí đặt dịch vụ', type: 'number' },
  eligible_audience: { label: 'Đủ điều kiện đối tượng', type: 'boolean' },
  tariff_confirmed: { label: 'Đã xác nhận biểu phí', type: 'boolean' },
  ticket_kind: { label: 'Loại vé', type: 'text' },
  service_kind: { label: 'Loại dịch vụ', type: 'text' },
  route: { label: 'Tuyến dịch vụ', type: 'text' },
  pier: { label: 'Bến', type: 'text' },
}

export function PlanningFactForm({ question, disabled, submit }: Props) {
  const { evidence, fields, issue } = question
  const { place_id, tariff_fingerprint } = evidence
  if (asksForBasicGardenTicket(question) && typeof place_id === 'string' && typeof tariff_fingerprint === 'string') {
    return (
      <button type="button" disabled={disabled} className="self-start rounded-lg bg-black px-3 py-1.5 text-sm text-white"
        onClick={() => submit(useGardenTicket, {
          kind: 'confirm_price_facts', place_id, tariff_fingerprint, selection: { service_scope: gardenScope },
        })}>
        {useGardenTicket}
      </button>
    )
  }
  const nights = issue === 'REQUIRED_AVAILABILITY' && fields.includes('accommodation_nights')
  const roomRequirement = issue === 'REQUIRED_AVAILABILITY' && fields.includes('trip.room_requirement')
  const price = issue === 'PRICE_FACTS'
  if (!nights && !price && !roomRequirement) return null

  const scopes = Array.isArray(evidence.service_scopes) ? evidence.service_scopes as string[] : []
  const rates = Array.isArray(evidence.rate_indexes) ? evidence.rate_indexes as number[] : []
  const roomField = roomRequirement || fields.includes('room_occupancies')
  const attendeesField = fields.includes('actual_attendees')
  const scopeField = fields.includes('service_scope') && scopes.length > 0
  const rateField = fields.includes('rate_index') && rates.length > 0
  const agesField = fields.includes('travelers.children_ages')
  const calculations = fields.filter((field) => field in calculationFields)
  const inputClass = 'rounded-lg border border-[#ddd] px-3 py-1.5 text-sm'
  if (price && !roomField && !attendeesField && !scopeField && !rateField && !agesField && !calculations.length) return null

  return (
    <form key={question.question_id} className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      if (nights) {
        const count = Number(values.get('nights'))
        submit(`Xác nhận ${count} đêm lưu trú`, { kind: 'confirm_accommodation_nights', nights: count })
        return
      }
      const selection: Record<string, unknown> = {}
      const ages = String(values.get('children_ages') ?? '').trim()
      if (ages) {
        submit('Xác nhận tuổi của các trẻ trong đoàn', {
          kind: 'confirm_request_patch',
          changes: [{ field: 'travelers.children_ages', previous: question.current_values['travelers.children_ages'],
            value: ages.split(/[ ,]+/).map(Number) }],
        })
        return
      }
      const scope = values.get('service_scope')
      const rate = values.get('rate_index')
      const room = values.get('room_occupancies')?.toString().trim()
      if (roomRequirement && room) {
        submit('Xác nhận cách phân phòng cho cả đoàn', {
          kind: 'confirm_request_patch',
          changes: [{ field: 'trip.room_requirement', previous: question.current_values['trip.room_requirement'],
            value: { occupancies: room.split(/[ ,]+/).map(Number) } }],
        })
        return
      }
      const attendees = values.get('actual_attendees')
      if (scope) selection.service_scope = scope
      if (rate) selection.rate_index = Number(rate)
      if (room) selection.room_occupancies = room.split(/[ ,]+/).map(Number)
      const inputs: Record<string, unknown> = {}
      if (attendees) inputs.actual_attendees = Number(attendees)
      for (const field of calculations) {
        const value = String(values.get(field) ?? '').trim()
        if (!value) continue
        const type = calculationFields[field].type
        inputs[field] = type === 'number' ? Number(value) : type === 'boolean' ? value === 'yes' : value
      }
      if (Object.keys(inputs).length) selection.calculation_inputs = inputs
      if (!Object.keys(selection).length || typeof place_id !== 'string' || typeof tariff_fingerprint !== 'string') return
      submit('Xác nhận thông tin áp dụng biểu giá', {
        kind: 'confirm_price_facts', place_id, tariff_fingerprint, selection,
      })
    }}>
      {nights && <input name="nights" aria-label="Số đêm lưu trú" placeholder="Số đêm lưu trú"
        type="number" min={0} step={1} required className={inputClass} />}
      {scopeField && <select name="service_scope" aria-label="Dịch vụ" required={fields.length === 1} className={inputClass}>
        <option value="">Chọn dịch vụ</option>
        {scopes.map((value, index) => (
          <option key={value} value={value}>
            {Object.hasOwn(serviceLabels, value) ? serviceLabels[value] : `Dịch vụ ${index + 1}`}
          </option>
        ))}
      </select>}
      {rateField && <select name="rate_index" aria-label="Mức giá" className={inputClass}>
        <option value="">Chọn mức giá</option>
        {rates.map((index) => <option key={index} value={index}>{`Mức ${index + 1}`}</option>)}
      </select>}
      {roomField && <input name="room_occupancies" aria-label="Số khách mỗi phòng"
        placeholder="Ví dụ 2 hoặc 2, 1" pattern="[1-9][0-9]*([ ,]+[1-9][0-9]*)*" required={fields.length === 1}
        className={inputClass} />}
      {attendeesField && <input name="actual_attendees" aria-label="Số khách sử dụng dịch vụ"
        placeholder="Số khách sử dụng dịch vụ" type="number" min={1} step={1}
        max={typeof evidence.party_size === 'number' ? evidence.party_size : undefined}
        className={inputClass} />}
      {agesField && <input name="children_ages" aria-label="Tuổi của từng trẻ"
        placeholder="Tuổi của từng trẻ, ví dụ 7, 12" pattern="[0-9]{1,3}([ ,]+[0-9]{1,3})*"
        className={inputClass} />}
      {calculations.map((field) => {
        const { label, type } = calculationFields[field]
        return type === 'boolean'
          ? <select key={field} name={field} aria-label={label} className={inputClass}>
            <option value="">{label}</option>
            <option value="yes">Có</option>
            <option value="no">Không</option>
          </select>
          : <input key={field} name={field} aria-label={label} placeholder={label}
            type={type} min={type === 'number' ? 1 : undefined} className={inputClass} />
      })}
      <button type="submit" disabled={disabled} className="rounded-lg bg-black px-3 py-1.5 text-sm text-white">
        Xác nhận
      </button>
    </form>
  )
}
