import { useId, useState, useSyncExternalStore } from 'react'
import type { FormEvent } from 'react'
import { KeyRound } from 'lucide-react'
import { MODELS, getAi, onAi, providerOf, removeKey, saveAi } from '../lib/ai'
import { Button } from './ui/Button'

type Props = { open: boolean; onOpenChange: (open: boolean) => void }

const field =
  'w-full rounded-xl border border-border bg-surface/60 px-3 py-2 text-sm text-foreground hover:border-brand/40'

/** Shows which AI answers, and lets the visitor use their own key. */
export function AiPanel({ open, onOpenChange }: Props) {
  const ai = useSyncExternalStore(onAi, getAi)
  const provider = providerOf(ai.key)
  const model = provider && MODELS[provider].find((m) => m.id === ai.models[provider])

  return (
    <section aria-label="AI model" className="rounded-2xl border border-border p-3 text-sm">
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 truncate font-semibold">
          <KeyRound className="mr-1.5 inline size-4 text-brand" aria-hidden="true" />
          {model ? `Your key · ${model.name}` : 'Free demo'}
        </p>
        <button
          onClick={() => onOpenChange(!open)}
          aria-expanded={open}
          className="shrink-0 font-semibold text-brand hover:underline"
        >
          {open ? 'Close' : ai.key ? 'Change' : 'Use my own key'}
        </button>
      </div>
      {open ? (
        <KeyForm onDone={() => onOpenChange(false)} />
      ) : (
        !ai.key && (
          <p className="mt-1.5 text-foreground-muted">
            Free AI models with a daily limit. Please do not upload private documents: the passages
            that answer a question go to the AI provider.
          </p>
        )
      )}
    </section>
  )
}

function KeyForm({ onDone }: { onDone: () => void }) {
  const id = useId() // the panel is on the page twice: sidebar and phone sheet
  const [draft, setDraft] = useState(getAi)
  const [error, setError] = useState<string | null>(null)
  const change = (part: Partial<typeof draft>) => setDraft({ ...draft, ...part })

  const provider = providerOf(draft.key.trim()) ?? 'openrouter'

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const key = draft.key.trim()
    if (!providerOf(key)) {
      setError('Paste an OpenRouter key (starts with sk-or-) or a Groq key (starts with gsk_).')
      return
    }
    saveAi({ ...draft, key })
    onDone()
  }

  return (
    <form onSubmit={submit} className="mt-3 space-y-3">
      <div>
        <label htmlFor={id} className="mb-1 block font-medium">
          OpenRouter or Groq API key
        </label>
        <input
          id={id}
          type="password"
          autoComplete="off"
          placeholder="sk-or-… or gsk_…"
          value={draft.key}
          onChange={(e) => change({ key: e.target.value })}
          className={field}
        />
        <p className="mt-1 text-foreground-muted">
          Get one at{' '}
          <a href="https://openrouter.ai/keys" target="_blank" rel="noreferrer" className="text-brand hover:underline">
            openrouter.ai/keys
          </a>{' '}
          or{' '}
          <a href="https://console.groq.com/keys" target="_blank" rel="noreferrer" className="text-brand hover:underline">
            console.groq.com/keys
          </a>
          .
        </p>
        {error && (
          <p role="alert" className="mt-1 text-destructive">
            {error}
          </p>
        )}
      </div>
      <label className="block">
        <span className="mb-1 block font-medium">Model</span>
        <select
          value={draft.models[provider]}
          onChange={(e) => change({ models: { ...draft.models, [provider]: e.target.value } })}
          className={field}
        >
          {MODELS[provider].map((m) => (
            <option key={m.id} value={m.id}>
              {m.name} ({m.note})
            </option>
          ))}
        </select>
      </label>
      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          checked={draft.remember}
          onChange={(e) => change({ remember: e.target.checked })}
          className="mt-0.5 size-4 accent-brand"
        />
        <span>
          Remember on this device{' '}
          <span className="text-foreground-muted">· saved in this browser; avoid on shared computers</span>
        </span>
      </label>
      <div className="flex gap-2">
        <Button type="submit" size="sm">
          Save
        </Button>
        {getAi().key && (
          <Button
            variant="secondary"
            size="sm"
            type="button"
            onClick={() => {
              removeKey()
              onDone()
            }}
          >
            Remove key
          </Button>
        )}
      </div>
      <p className="text-foreground-muted">
        Your key is sent only with your questions and never stored on the server. The provider bills
        you: a typical question costs well under one cent, and nothing with a free model.
      </p>
    </form>
  )
}
