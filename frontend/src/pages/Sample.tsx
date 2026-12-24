import { useState } from 'react'
import { Link } from 'react-router-dom'
import { FileText } from 'lucide-react'
import { MessageList } from '../components/MessageList'
import { SourcesDrawer } from '../components/SourcesDrawer'
import { Button } from '../components/ui/Button'
import { Logo } from '../components/ui/Logo'
import { ThemeToggle } from '../components/ui/ThemeToggle'
import { SAMPLE, useSampleRun } from '../hooks/useSampleRun'

/** A prepared conversation about the sample document, for visitors without a key and for
 * days when the free demo is used up. */
export function Sample() {
  const { turns, ask } = useSampleRun()
  const [drawer, setDrawer] = useState<{ turnId: number; n: number } | null>(null)

  return (
    <div className="flex h-dvh flex-col">
      <header className="z-20 px-3 pt-3">
        <div className="glass flex items-center justify-between rounded-2xl px-4 py-2.5">
          <Link to="/" aria-label="DocChat home">
            <Logo />
          </Link>
          <div className="flex items-center gap-2 sm:gap-3">
            <ThemeToggle />
            <Link to="/register">
              <Button size="sm" className="whitespace-nowrap">
                Use your PDF
              </Button>
            </Link>
          </div>
        </div>
      </header>

      <p className="mx-3 mt-3 rounded-xl border border-dashed border-brand/50 bg-brand/5 px-4 py-2.5 text-sm">
        <strong>Prepared sample, not a live AI run.</strong> The answers were written in advance. The
        passages come from the real document.
      </p>

      <main className="flex flex-1 flex-col gap-3 overflow-hidden p-3 lg:grid lg:grid-cols-[20rem_1fr]">
        <aside className="glass shrink-0 overflow-y-auto rounded-2xl p-4">
          <a
            href="/sample.pdf"
            target="_blank"
            rel="noreferrer"
            className="mb-4 hidden items-center gap-2.5 rounded-xl border border-border bg-surface-muted/60 p-3 hover:border-brand/30 lg:flex"
          >
            <FileText className="size-5 shrink-0 text-brand" aria-hidden="true" />
            <span className="text-sm">
              <span className="block font-medium">sample.pdf</span>
              <span className="text-foreground-muted">
                “The Yellow Wallpaper”, a short story · {SAMPLE.pages} pages
              </span>
            </span>
          </a>
          <h2 className="mb-2 text-xs font-bold uppercase tracking-wider text-foreground-muted">
            Pick a question
          </h2>
          <ul className="flex gap-2 overflow-x-auto lg:block lg:space-y-2">
            {SAMPLE.turns.map((turn, i) => (
              <li key={turn.question} className="w-52 shrink-0 lg:w-auto">
                <button
                  onClick={() => ask(i)}
                  className="h-full w-full rounded-xl border border-border px-3 py-2 text-left text-sm font-medium transition-colors hover:border-brand/40 hover:text-brand"
                >
                  {turn.question}
                </button>
              </li>
            ))}
          </ul>
        </aside>

        <section aria-label="Answers" className="glass min-h-0 flex-1 overflow-y-auto rounded-2xl">
          {turns.length === 0 ? (
            <p className="grid h-full place-items-center px-6 text-center text-foreground-muted">
              Pick a question. Then click a number in the answer to see the passage behind it.
            </p>
          ) : (
            <MessageList turns={turns} onCitationClick={(turnId, n) => setDrawer({ turnId, n })} />
          )}
        </section>
      </main>

      <SourcesDrawer
        sources={turns.find((t) => t.id === drawer?.turnId)?.sources ?? []}
        activeN={drawer?.n ?? null}
        onClose={() => setDrawer(null)}
      />
    </div>
  )
}
