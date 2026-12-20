import type { Element, Root } from 'hast'
import Markdown from 'react-markdown'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import { formatPlaceDetails } from './formatPlaceDetails'
import './ChatMarkdown.css'

function readFact(node?: Element) {
  const [prefix, label, value, ...rest] = node?.children ?? []
  if (prefix?.type === 'text' && /^\p{Extended_Pictographic}\uFE0F?\s+$/u.test(prefix.value)
    && label?.type === 'element' && label.tagName === 'strong' && label.children.length === 1
    && label.children[0].type === 'text' && label.children[0].value.endsWith(':')
    && value?.type === 'text' && value.value.trim() && !rest.length) {
    return { label: label.children[0].value, value: value.value.trim() }
  }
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
  return (
    <div className="chat-markdown">
      <Markdown
        remarkPlugins={[remarkGfm, remarkBreaks]}
        rehypePlugins={[
          showRawHtmlAsText,
          formatPlaceDetails,
          ...(tripOverviewLabels?.size ? [hideTripFacts(tripOverviewLabels)] : []),
        ]}
        components={{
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
