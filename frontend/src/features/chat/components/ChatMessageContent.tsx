import { Fragment } from 'react'

// Render presentation syntax only; keep the original message and its values intact.
function InlineContent({ text }: { text: string }) {
  return text.split(/(\*\*[^*\n]+\*\*)/g).map((part, index) =>
    part.startsWith('**') && part.endsWith('**') && part.length > 4
      ? <strong key={index} className="font-semibold text-[#23412a]">{part.slice(2, -2)}</strong>
      : <Fragment key={index}>{part}</Fragment>,
  )
}

const listItemPattern = /^(\d+)[.)]\s+(.+)$/

export function ChatMessageContent({ content }: { content: string }) {
  const lines = content.split(/\r?\n/)
  const blocks: { kind: 'paragraph' | 'list'; lines: string[]; start?: number }[] = []

  for (const line of lines) {
    if (!line.trim()) {
      // Blank lines separate paragraphs, but may occur between numbered items.
      if (blocks.at(-1)?.kind === 'paragraph') blocks.push({ kind: 'paragraph', lines: [] })
      continue
    }
    const item = listItemPattern.exec(line)
    const previous = blocks.at(-1)
    if (item) {
      if (previous?.kind === 'list' && Number(item[1]) === previous.start! + previous.lines.length) {
        previous.lines.push(item[2])
      } else {
        blocks.push({ kind: 'list', lines: [item[2]], start: Number(item[1]) })
      }
    } else if (previous?.kind === 'paragraph') {
      previous.lines.push(line)
    } else {
      blocks.push({ kind: 'paragraph', lines: [line] })
    }
  }

  return (
    <div className="min-w-0 space-y-3 text-left text-[15px] leading-7 [overflow-wrap:anywhere]">
      {blocks.filter((block) => block.lines.length).map((block, index) => block.kind === 'list' ? (
        <ol key={index} start={block.start} className="m-0 list-decimal space-y-2 rounded-2xl border border-[#e3e8e1] bg-[#f6f8f5] py-3 pr-4 pl-10 marker:font-semibold marker:text-[#426b48]">
          {block.lines.map((line, itemIndex) => (
            <li key={itemIndex} className="pl-1"><InlineContent text={line} /></li>
          ))}
        </ol>
      ) : (
        <p key={index} className="m-0 whitespace-pre-wrap"><InlineContent text={block.lines.join('\n')} /></p>
      ))}
    </div>
  )
}
