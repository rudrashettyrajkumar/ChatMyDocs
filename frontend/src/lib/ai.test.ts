// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from 'vitest'

const KEY = 'sk-or-v1-0123456789'
let ai: typeof import('./ai')
const reload = async () => {
  vi.resetModules()
  ai = await import('./ai')
}
beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  await reload()
})

it('sends nothing in demo mode', () => {
  expect(ai.aiHeaders()).toEqual({})
})

it('keeps a key for the session only, unless asked to remember it', async () => {
  ai.saveAi({ ...ai.getAi(), key: KEY })
  expect(JSON.stringify(localStorage)).not.toContain(KEY)
  await reload()
  expect(ai.aiHeaders()['X-AI-Key']).toBe(KEY)
  ai.forgetUnrememberedKey()
  expect(ai.aiHeaders()).toEqual({})
  expect(JSON.stringify(sessionStorage)).not.toContain(KEY)
})

it('remembers a key until it is removed', async () => {
  ai.saveAi({ ...ai.getAi(), key: KEY, remember: true })
  sessionStorage.clear()
  await reload()
  ai.forgetUnrememberedKey()
  expect(ai.getAi()).toMatchObject({ key: KEY, remember: true })
  ai.removeKey()
  expect(JSON.stringify(localStorage)).not.toContain(KEY)
})

it('falls back to a suggested model when the saved one was withdrawn', async () => {
  localStorage.setItem('docchat_ai_model_groq', 'vendor/retired')
  await reload()
  expect(ai.getAi().models.groq).toBe(ai.MODELS.groq[0].id)
})

it('chooses the provider and its model from the key', () => {
  ai.saveAi({ ...ai.getAi(), key: 'gsk_0123456789' })
  expect(ai.aiHeaders()['X-AI-Model']).toBe(ai.MODELS.groq[0].id)
  expect(ai.providerOf('sk-proj-0123456789')).toBeNull()
})
