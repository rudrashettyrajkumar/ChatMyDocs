/** The JWT is the single tenant credential now (the old anonymous session id is
 *  gone). Kept in localStorage so a refresh stays signed in; mirrored in a
 *  module variable so the API client reads it without a storage hit per call. */
const KEY = 'docchat_token'
const GUEST_ENDED = 'docchat_guest_ended'

let token: string | null = localStorage.getItem(KEY)
let onUnauthorized: (() => void) | null = null

export const getToken = (): string | null => token

export function setToken(value: string): void {
  token = value
  localStorage.setItem(KEY, value)
  sessionStorage.removeItem(GUEST_ENDED)
}

function isGuestToken(value: string | null): boolean {
  try {
    const payload = value!.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
    return /^guest-.*@demo\.local$/.test(JSON.parse(atob(payload)).email)
  } catch {
    return false
  }
}

/** True after the server ended a guest session. A guest has no password, so the sign-in
 *  page would be a dead end: the landing page explains it and offers a new start. */
export const guestSessionEnded = (): boolean => sessionStorage.getItem(GUEST_ENDED) !== null

export function clearToken(): void {
  token = null
  localStorage.removeItem(KEY)
}

/** AuthContext registers a callback here so any 401 from the API (expired or
 *  revoked token) transparently logs the user out and bounces them to sign-in. */
export function setUnauthorizedHandler(fn: () => void): void {
  onUnauthorized = fn
}

export function handleUnauthorized(): void {
  if (isGuestToken(token)) sessionStorage.setItem(GUEST_ENDED, '1')
  clearToken()
  onUnauthorized?.()
}
