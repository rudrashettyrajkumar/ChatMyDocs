/** Free hosting puts the server to sleep when nobody uses it, and starting again
 * takes one to two minutes. Every API call goes through `apiFetch`, which waits for the
 * server first, so a cold start shows `ServerNotice` instead of an error. */
import { ApiError } from './types'

const API_URL = import.meta.env.VITE_API_URL as string

const SLOW_MS = 2_500 // no answer by now: the server was asleep
const WAKE_LIMIT_MS = 240_000
const RETRY_MS = 3_000
const FRESH_MS = 10 * 60_000 // below the 15 idle minutes after which it sleeps

export type ServerState = 'ready' | 'waking' | 'down'

let state: ServerState = 'ready'
let lastAnswer = 0
let probe: Promise<boolean> | null = null
const listeners = new Set<() => void>()

function setState(next: ServerState) {
  if (next === state) return
  state = next
  listeners.forEach((listener) => listener())
}

export const getServerState = (): ServerState => state

export function onServerState(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

async function answers(): Promise<boolean> {
  try {
    const res = await fetch(`${API_URL}/livez`, {
      cache: 'no-store',
      signal: AbortSignal.timeout(100_000),
    })
    return res.ok && (await res.json()).status === 'ok'
  } catch {
    return false // refused, or the host's own "starting" page
  }
}

async function wake(): Promise<boolean> {
  const started = Date.now()
  const slow = setTimeout(() => setState('waking'), state === 'down' ? 0 : SLOW_MS)
  try {
    while (Date.now() - started < WAKE_LIMIT_MS) {
      if (await answers()) {
        lastAnswer = Date.now()
        clearTimeout(slow)
        setState('ready')
        return true
      }
      await new Promise((resolve) => setTimeout(resolve, RETRY_MS))
    }
    setState('down')
    return false
  } finally {
    clearTimeout(slow)
    probe = null
  }
}

/** Resolves once the server answers; `false` if it did not start in time. */
export function serverReady(): Promise<boolean> {
  if (Date.now() - lastAnswer < FRESH_MS) return Promise.resolve(true)
  return (probe ??= wake())
}

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  if (!(await serverReady())) {
    throw new ApiError(
      { error: 'server_down', detail: 'The server is not responding. Please try again in a minute.' },
      503,
    )
  }
  try {
    const res = await fetch(`${API_URL}${path}`, init)
    if (res.status < 500) lastAnswer = Date.now()
    return res
  } catch (err) {
    lastAnswer = 0 // check again before the next call
    throw err
  }
}
