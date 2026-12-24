// @vitest-environment jsdom
// Regression: react-markdown stripped the old `citation:` links, so a citation
// could not be opened from an answer.
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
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

it('offers the own key and the prepared sample when the demo is used up', () => {
  const turn = {
    id: 1,
    question: 'When?',
    answer: '',
    status: 'rate_limited',
    code: 'demo_limit',
    detail: 'The free demo has reached its limit for today.',
    sources: [],
  } as Turn
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <MessageList turns={[turn]} onCitationClick={() => {}} onUseOwnKey={() => {}} />
    </MemoryRouter>,
  )
  expect(html).toContain('reached its limit')
  expect(html).toContain('Key and model')
  expect(html).toContain('href="/sample"')
})
