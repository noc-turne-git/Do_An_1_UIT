import type { Element, Root } from 'hast'
import Markdown from 'react-markdown'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import { hasRichFactBlock } from '../services/chatPresentation'
import './ChatMarkdown.css'

function factLabel(node?: Element) {
  const [prefix, label, value, ...rest] = node?.children ?? []
  if (prefix?.type === 'text' && /^\p{Extended_Pictographic}\uFE0F?\s+$/u.test(prefix.value)
    && label?.type === 'element' && label.tagName === 'strong' && label.children.length === 1
    && label.children[0].type === 'text' && label.children[0].value.endsWith(':')
    && value?.type === 'text' && value.value.trim() && !rest.length) {
    return label.children[0].value
  }
}

function hideTripFacts(labels: ReadonlySet<string>) {
  return () => (tree: Root) => {
    tree.children = tree.children.filter((node) => {
      if (node.type === 'text') return Boolean(node.value.trim())
      const label = node.type === 'element' && node.tagName === 'p' ? factLabel(node) : undefined
      return label === undefined || !labels.has(label)
    })
  }
}

export function ChatMarkdown({ content, tripOverviewLabels }: { content: string; tripOverviewLabels?: ReadonlySet<string> }) {
  const richFacts = hasRichFactBlock(content)
  return (
    <div className="chat-markdown">
      <Markdown
        remarkPlugins={[remarkGfm, remarkBreaks]}
        rehypePlugins={tripOverviewLabels?.size ? [hideTripFacts(tripOverviewLabels)] : []}
        components={{
          p: ({ node, children }) => <p className={richFacts && factLabel(node) ? 'chat-markdown-fact' : undefined}>{children}</p>,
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
