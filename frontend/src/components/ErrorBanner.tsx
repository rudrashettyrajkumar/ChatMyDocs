import { AlertTriangle } from 'lucide-react'
import type { ReactNode } from 'react'

type Props = {
  message: string
  onRetry?: () => void
  children?: ReactNode
}

export function ErrorBanner({ message, onRetry, children }: Props) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-foreground">
      <AlertTriangle className="size-5 shrink-0 text-destructive" aria-hidden="true" />
      <span className="min-w-48 flex-1">{message}</span>
      {onRetry && (
        <button
          onClick={onRetry}
          className="shrink-0 rounded-md border border-border px-3 py-1.5 font-medium hover:border-accent hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          Retry
        </button>
      )}
      {children}
    </div>
  )
}
