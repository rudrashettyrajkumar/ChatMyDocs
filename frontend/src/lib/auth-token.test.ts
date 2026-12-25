// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from 'vitest'

const tokenFor = (email: string) => `h.${btoa(JSON.stringify({ email }))}.s`
let auth: typeof import('./auth-token')

beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  vi.resetModules()
  auth = await import('./auth-token')
})

it('remembers that a guest session ended, until the next sign-in', () => {
  auth.setToken(tokenFor('guest-1b4e28ba-2fa1-41d2-883f-0016d3cca427@demo.local'))
  expect(auth.guestSessionEnded()).toBe(false)
  auth.handleUnauthorized()
  expect(auth.getToken()).toBeNull()
  expect(auth.guestSessionEnded()).toBe(true)
  auth.setToken(tokenFor('ana@example.com'))
  expect(auth.guestSessionEnded()).toBe(false)
})

it('sends registered visitors to the sign-in page as before', () => {
  auth.setToken(tokenFor('ana@example.com'))
  auth.handleUnauthorized()
  expect(auth.guestSessionEnded()).toBe(false)
  auth.setToken('not a token')
  auth.handleUnauthorized()
  expect(auth.guestSessionEnded()).toBe(false)
})
