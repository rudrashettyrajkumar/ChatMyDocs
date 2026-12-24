/** Which AI answers: the free demo (no key) or the visitor's own key.
 * The key is saved only in this browser: until the tab closes, or in localStorage when the
 * visitor ticks "Remember on this device". It is sent to our server as a header of each question. */
import catalog from '../../../backend/models.json'

export type Provider = keyof typeof catalog
export type AiSettings = { key: string; models: Record<Provider, string>; remember: boolean }
export const MODELS = catalog

const KEY = 'docchat_ai_key'
const MODEL = 'docchat_ai_model_'

const savedModel = (provider: Provider) => {
  const saved = localStorage.getItem(MODEL + provider)
  return MODELS[provider].find((m) => m.id === saved)?.id ?? MODELS[provider][0].id
}

function load(): AiSettings {
  const remembered = localStorage.getItem(KEY)
  return {
    key: remembered ?? sessionStorage.getItem(KEY) ?? '',
    models: { openrouter: savedModel('openrouter'), groq: savedModel('groq') },
    remember: remembered !== null,
  }
}

/** The provider follows from the key. `null`: not a key this site can use. */
export function providerOf(key: string): Provider | null {
  if (/^sk-or-[\w-]{8,250}$/.test(key)) return 'openrouter'
  if (/^gsk_[\w-]{8,250}$/.test(key)) return 'groq'
  return null
}

let settings = load()
const listeners = new Set<() => void>()

export const getAi = (): AiSettings => settings

export function onAi(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function saveAi(next: AiSettings): void {
  localStorage.removeItem(KEY)
  sessionStorage.removeItem(KEY)
  if (next.key) (next.remember ? localStorage : sessionStorage).setItem(KEY, next.key)
  localStorage.setItem(MODEL + 'openrouter', next.models.openrouter)
  localStorage.setItem(MODEL + 'groq', next.models.groq)
  settings = next
  listeners.forEach((listener) => listener())
}

export const removeKey = (): void => saveAi({ ...settings, key: '', remember: false })

/** On sign-out: the next person at this computer must not use the key. */
export function forgetUnrememberedKey(): void {
  if (settings.key && !settings.remember) removeKey()
}

export function aiHeaders(): Record<string, string> {
  const provider = providerOf(settings.key)
  return provider ? { 'X-AI-Key': settings.key, 'X-AI-Model': settings.models[provider] } : {}
}

/** Errors that another key or model solves. */
export const AI_ERRORS = new Set([
  'demo_limit',
  'demo_busy',
  'demo_off',
  'invalid_key',
  'no_credit',
  'model_unavailable',
  'rate_limited',
  'provider_down',
])
