// @vitest-environment jsdom
// Regression: react-markdown stripped the old `citation:` links, so a citation
// could not be opened from an answer.
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { Turn } from '../hooks/useChatStream'
import { MessageList } from './MessageList'

it('renders a citation as a button and drops numbers without a source', () => {
  const turn = {
    id: 1,
    question: 'When?',
    answer: 'Thirty days [1]. Unknown [7].',
    status: 'done',
    sources: [{ n: 1, doc_id: 'd', filename: 'a.pdf', pages: '3', snippet: 's', score: 1, cited: true }],
  } as unknown as Turn
  const html = renderToStaticMarkup(
    <MessageList turns={[turn]} onCitationClick={() => {}} onRetry={() => {}} />,
  )
  expect(html).toMatch(/<button[^>]*aria-label="View source 1"/)
  expect(html).not.toContain('7')
})
