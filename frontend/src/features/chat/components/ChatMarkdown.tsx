import type { Element, Root } from 'hast'
import { Compass, Route, UsersRound, Wallet, type LucideIcon } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import { hasRichFactBlock } from '../services/chatPresentation'
import { ChatTripOverviewCard } from './ChatRichCards'
import './ChatMarkdown.css'

const factIcons: Partial<Record<string, LucideIcon>> = {
  'Số khách:': UsersRound, 'Số người:': UsersRound, 'Ngân sách:': Wallet,
  'Di chuyển:': Route, 'Nhịp độ:': Compass,
}
const overviewLabels = new Set(['Điểm đến:', 'Thời gian:', 'Thời lượng:', 'Sở thích:', ...Object.keys(factIcons)])

function readFact(node?: Element) {
  const [prefix, label, value, ...rest] = node?.children ?? []
  if (prefix?.type === 'text' && /^\p{Extended_Pictographic}\uFE0F?\s+$/u.test(prefix.value)
    && label?.type === 'element' && label.tagName === 'strong' && label.children.length === 1
    && label.children[0].type === 'text' && label.children[0].value.endsWith(':')
    && value?.type === 'text' && value.value.trim() && !rest.length) {
    return { label: label.children[0].value, value: value.value.trim() }
  }
}

function groupTripFacts() {
  return (tree: Root) => {
    const children: Root['children'] = []
    let group: Element | undefined
    for (const node of tree.children) {
      const fact = node.type === 'element' && node.tagName === 'p' ? readFact(node) : undefined
      if (node.type === 'element' && fact && overviewLabels.has(fact.label)) {
        if (!group) {
          group = { type: 'element', tagName: 'div', properties: { dataTripOverview: true }, children: [] }
          children.push(group)
        }
        group.children.push(node)
      } else if (!group || node.type !== 'text' || node.value.trim()) {
        group = undefined
        children.push(node)
      }
    }
    tree.children = children
  }
}

function LegacyTripOverview({ node }: { node: Element }) {
  const facts = node.children.flatMap((child) => {
    const fact = child.type === 'element' ? readFact(child) : undefined
    return fact ? [fact] : []
  })
  const values = (...labels: string[]) => facts.filter((fact) => labels.includes(fact.label)).map((fact) => fact.value)
  const details = facts.flatMap(({ label, value }) => {
    const icon = factIcons[label]
    return icon ? [{ label: label.slice(0, -1), icon, value }] : []
  })
  return <ChatTripOverviewCard destination={values('Điểm đến:').join(' · ')}
    timing={values('Thời gian:', 'Thời lượng:').join(' · ')} details={details} interests={values('Sở thích:')} />
}

function hideTripFacts(labels: ReadonlySet<string>) {
  return () => (tree: Root) => {
    tree.children = tree.children.filter((node) => {
      if (node.type === 'text') return Boolean(node.value.trim())
      const fact = node.type === 'element' && node.tagName === 'p' ? readFact(node) : undefined
      return !fact || !labels.has(fact.label)
    })
  }
}

function showRawHtmlAsText() {
  return (tree: Root) => {
    tree.children = tree.children.map((node) => node.type === 'raw' ? {
      type: 'element',
      tagName: 'p',
      properties: { className: ['whitespace-pre-wrap'] },
      children: [{ type: 'text', value: node.value.trimEnd() }],
    } : node)
  }
}

export function ChatMarkdown({ content, tripOverviewLabels }: { content: string; tripOverviewLabels?: ReadonlySet<string> }) {
  const richFacts = hasRichFactBlock(content)
  return (
    <div className="chat-markdown">
      <Markdown
        remarkPlugins={[remarkGfm, remarkBreaks]}
        rehypePlugins={[
          showRawHtmlAsText,
          ...(tripOverviewLabels?.size ? [hideTripFacts(tripOverviewLabels)] : []),
          ...(richFacts ? [groupTripFacts] : []),
        ]}
        components={{
          div: ({ node, children, ...props }) => node?.properties.dataTripOverview
            ? <LegacyTripOverview node={node} />
            : <div {...props}>{children}</div>,
          table: ({ children }) => (
            <div className="chat-markdown-table">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {content}
      </Markdown>
    </div>
  )
}
