import { BedDouble, CalendarDays, Flag, MapPin } from 'lucide-react'
import { ChatMarkdown } from './ChatMarkdown'

type Activity = { start: string; end: string; label: string; place: string; cost?: string }
type Day = {
  number: string
  date: string
  flexibleCostLine?: string
  start?: string
  end?: string
  activities: Activity[]
  emptyMessage?: string
}

const heading = 'Lịch trình chuyến đi'
const dayPattern = /^Ngày (\d+) · (\d{2}\/\d{2}\/\d{4}|chưa cung cấp)$/
const flexibleCostPattern = /^Chi phí linh hoạt · .+$/
const activityPattern = /^•\s+(\d{2}:\d{2})[–-](\d{2}:\d{2}) · ([^·]+?) tại (.+?)(?: · Chi phí: (.+))?$/
const startPattern = /^Điểm xuất phát · (.+)$/
const endPattern = /^(?:Điểm kết thúc · .+|\d{2}:\d{2} · Đến .+)$/
const footerPattern = /^(?:Chi phí ước tính |Di chuyển bằng |Chưa xác minh tuyến|Thời gian di chuyển qua đầu mở|Tình trạng phòng |Bữa ăn chưa xếp được |Lịch chỉ tính đường bộ đến điểm tiếp cận|Đường bộ đến ga cáp treo|Một số chặng dùng ước tính từ khoảng cách đường chim bay|Tuyến và thời gian xe máy đang tham khảo)/

// Saved assistant messages contain the same itinerary summary as new turns.
function readItinerary(content: string) {
  const lines = content.trim().split(/\r?\n/)
  const headingIndex = lines.indexOf(heading)
  if (headingIndex < 0) return null

  const introduction = lines.slice(0, headingIndex).join('\n').trim()
  const overview: string[] = []
  const days: Day[] = []
  const footer: string[] = []
  let currentDay: Day | undefined

  for (const rawLine of lines.slice(headingIndex + 1)) {
    const line = rawLine.trim()
    if (!line) continue
    if (footer.length || footerPattern.test(line)) {
      footer.push(line)
      continue
    }
    const day = dayPattern.exec(line)
    if (day) {
      currentDay = { number: day[1], date: day[2], activities: [] }
      days.push(currentDay)
      continue
    }
    if (!currentDay) {
      overview.push(line)
      continue
    }

    const activity = activityPattern.exec(line)
    const start = startPattern.exec(line)
    if (activity) {
      const [, from, to, label, place, cost] = activity
      currentDay.activities.push({ start: from, end: to, label, place, cost })
    } else if (flexibleCostPattern.test(line)) {
      currentDay.flexibleCostLine = line
    } else if (start) {
      currentDay.start = start[1]
    } else if (endPattern.test(line)) {
      currentDay.end = line.replace(/^Điểm kết thúc · /, 'Điểm kết thúc tại ')
    } else if (line === 'Không có hoạt động được xếp lịch.') {
      currentDay.emptyMessage = line
    } else {
      return null
    }
  }

  if (!days.length || days.some((day) => !day.activities.length && !day.emptyMessage)) return null
  return { introduction, overview, days, footer }
}

export function ChatItinerary({ content, itineraryDisplay, allowItineraryFromContent, tripOverviewLabels }: {
  content: string; itineraryDisplay?: string | null; allowItineraryFromContent?: boolean
  tripOverviewLabels?: ReadonlySet<string>
}) {
  const contentItinerary = allowItineraryFromContent ? readItinerary(content) : null
  const itinerary = contentItinerary ?? (itineraryDisplay ? readItinerary(itineraryDisplay) : null)
  if (!itinerary) return <ChatMarkdown content={content} tripOverviewLabels={tripOverviewLabels} />
  const introduction = contentItinerary || content.trim() === itineraryDisplay?.trim()
    ? itinerary.introduction : content

  return (
    <div className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
      {introduction && (
        <ChatMarkdown content={introduction} tripOverviewLabels={tripOverviewLabels} />
      )}
      <section aria-label={heading} className="space-y-3">
        <header className="rounded-2xl border border-[#d9e7d6] bg-[#eff6ec] px-4 py-3 text-[#23412a]">
          <h2 className="m-0 text-lg font-semibold tracking-tight">{heading}</h2>
          {itinerary.overview.map((line, index) => (
            <p key={index} className="mt-1.5 mb-0 flex items-start gap-2 text-sm leading-5">
              {line.startsWith('Lưu trú ') && <BedDouble aria-hidden="true" size={16} className="mt-0.5 shrink-0" />}
              <span>{line}</span>
            </p>
          ))}
        </header>

        {itinerary.days.map((day) => (
          <section key={day.number} aria-label={`Ngày ${day.number} · ${day.date}`}
            className="overflow-hidden rounded-2xl border border-[#e3e8e1] bg-white">
            <header className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-[#e3e8e1] bg-[#f6f8f5] px-3 py-2.5 sm:px-4">
              <CalendarDays aria-hidden="true" size={17} className="shrink-0 text-[#426b48]" />
              <h3 className="m-0 text-sm font-semibold text-[#23412a]">Ngày {day.number}</h3>
              <span className="text-sm text-[#536253]">{day.date}</span>
            </header>
            {day.flexibleCostLine && (
              <p className="m-0 px-3 py-2.5 text-xs leading-5 text-[#536253] sm:px-4">{day.flexibleCostLine}</p>
            )}
            {day.start && (
              <p className="m-0 flex items-start gap-2 px-3 py-2.5 text-xs leading-5 text-[#536253] sm:px-4">
                <MapPin aria-hidden="true" size={14} className="mt-0.5 shrink-0" />
                <span>Xuất phát từ <strong className="font-medium text-[#27382a]">{day.start}</strong></span>
              </p>
            )}
            {day.activities.length > 0 && (
              <table className="w-full table-fixed border-collapse text-left">
                <thead className="bg-[#fafbf9] text-xs font-medium text-[#536253]">
                  <tr>
                    <th scope="col" className="w-24 px-3 py-2 font-medium sm:w-28 sm:px-4">Giờ</th>
                    <th scope="col" className="py-2 pr-3 font-medium sm:pr-4">Hoạt động</th>
                    <th scope="col" className="w-28 py-2 pr-3 text-right font-medium sm:w-44 sm:pr-4">Chi phí dự kiến</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#edf0eb]">
                  {day.activities.map((activity, index) => (
                    <tr key={index}>
                      <td className="relative whitespace-nowrap py-2.5 pr-2 pl-5 align-top text-xs leading-5 font-semibold text-[#32613b] tabular-nums sm:pl-6">
                        <span aria-hidden="true" className="absolute top-4 left-2 h-2 w-2 rounded-full border-2 border-white bg-[#4e7956] ring-1 ring-[#a9c8ac] sm:left-2.5" />
                        {index < day.activities.length - 1 && <span aria-hidden="true" className="absolute top-6 -bottom-4 left-[11px] w-px bg-[#c9ddcb] sm:left-[13px]" />}
                        <time dateTime={activity.start}>{activity.start}</time>–<time dateTime={activity.end}>{activity.end}</time>
                      </td>
                      <td className="py-2.5 pr-3 align-top leading-5 sm:pr-4">
                        <p className="m-0 text-sm font-medium text-[#202b21]">{activity.place}</p>
                        <span className="block text-xs text-[#536253]">{activity.label}</span>
                      </td>
                      <td className="py-2.5 pr-3 text-right align-top text-xs leading-5 font-medium text-[#27382a] tabular-nums sm:pr-4">
                        {activity.cost ?? 'Chưa có giá'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {day.emptyMessage && <p className="m-0 px-3 py-2.5 text-sm text-[#536253] sm:px-4">{day.emptyMessage}</p>}
            {day.end && (
              <p className="m-0 flex items-start gap-2 border-t border-[#edf0eb] px-3 py-2.5 text-xs leading-5 text-[#536253] sm:px-4">
                <Flag aria-hidden="true" size={14} className="mt-0.5 shrink-0" />
                <span>{day.end}</span>
              </p>
            )}
          </section>
        ))}

        {itinerary.footer.length > 0 && (
          <div className="space-y-2 rounded-2xl border border-[#e3e8e1] bg-[#f6f8f5] px-4 py-3 text-xs leading-5 text-[#536253]">
            {itinerary.footer.map((line, index) => {
              const cost = /^(Chi phí ước tính .+?) · (.+)$/.exec(line)
              return cost ? (
                <p key={index} className="m-0">
                  <span className="block">{cost[1]}</span>
                  <strong className="text-base font-semibold text-[#23412a]">{cost[2]}</strong>
                </p>
              ) : <p key={index} className="m-0">{line}</p>
            })}
          </div>
        )}
      </section>
    </div>
  )
}
