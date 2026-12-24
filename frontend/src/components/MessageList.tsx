import { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import type { Components } from 'react-markdown'
import { Loader2 } from 'lucide-react'
import type { Turn } from '../hooks/useChatStream'
import { CitationChip } from './CitationChip'
import { ErrorBanner } from './ErrorBanner'
import { AI_ERRORS } from '../lib/ai'
import { annotateCitations, CITATION_HREF } from '../lib/citations'

type Props = {
  turns: Turn[]
  onCitationClick: (turnId: number, n: number) => void
  onRetry?: (turnId: number) => void
  /** Opens the place where the visitor enters their own key. */
  onUseOwnKey?: () => void
}

function markdownComponents(turnId: number, onCitationClick: Props['onCitationClick']): Components {
  return {
    a: ({ href, children }) => {
      if (href?.startsWith(CITATION_HREF)) {
        const n = Number(href.slice(CITATION_HREF.length))
        return <CitationChip n={n} onClick={() => onCitationClick(turnId, n)} />
      }
      return (
        <a href={href} target="_blank" rel="noreferrer" className="underline">
          {children}
        </a>
      )
    },
  }
}

export function MessageList({ turns, onCitationClick, onRetry, onUseOwnKey }: Props) {
  const list = useRef<HTMLDivElement>(null)
  const last = turns[turns.length - 1]

  // Keep the newest text in view: always for a new question, then only while the reader
  // has not scrolled up.
  useEffect(() => {
    const box = list.current?.parentElement
    if (box) box.scrollTop = box.scrollHeight
  }, [turns.length])
  useEffect(() => {
    const box = list.current?.parentElement
    if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 160) box.scrollTop = box.scrollHeight
  }, [last?.answer, last?.status])

  return (
    <div ref={list} className="flex flex-col gap-6 px-4 py-6">
      {turns.map((turn) => {
        const displayText =
          turn.status === 'streaming' || turn.status === 'reconnecting'
            ? turn.answer
            : annotateCitations(turn.answer, turn.sources)

        return (
          <div key={turn.id} className="flex animate-fade-up flex-col gap-3">
            <div className="flex justify-end">
              <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-brand-gradient px-4 py-2.5 text-base text-white shadow-glow">
                {turn.question}
              </div>
            </div>

            <div className="max-w-[85%] rounded-2xl rounded-bl-sm border border-border bg-surface/50 px-4 py-3 text-base leading-relaxed">
              {turn.answer && (
                <div className="prose prose-sm prose-slate max-w-none dark:prose-invert">
                  <ReactMarkdown components={markdownComponents(turn.id, onCitationClick)}>
                    {displayText}
                  </ReactMarkdown>
                </div>
              )}

              {turn.status === 'streaming' && (
                <span
                  className="ml-0.5 inline-block h-4 w-0.5 animate-blink bg-brand align-middle motion-reduce:animate-none"
                  aria-hidden="true"
                />
              )}

              {turn.status === 'reconnecting' && (
                <div className="mt-2 flex items-center gap-2 text-sm text-foreground-muted">
                  <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                  Reconnecting…
                </div>
              )}

              {(turn.status === 'error' || turn.status === 'rate_limited') && (
                <div className="mt-2">
                  <ErrorBanner
                    message={turn.detail ?? 'Something went wrong.'}
                    onRetry={turn.status === 'error' && onRetry ? () => onRetry(turn.id) : undefined}
                  >
                    {turn.code && AI_ERRORS.has(turn.code) && (
                      <>
                        {onUseOwnKey && (
                          <button onClick={onUseOwnKey} className="font-semibold text-brand hover:underline">
                            Key and model
                          </button>
                        )}
                        <Link to="/sample" className="font-semibold text-brand hover:underline">
                          Prepared sample
                        </Link>
                      </>
                    )}
                  </ErrorBanner>
                </div>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}
