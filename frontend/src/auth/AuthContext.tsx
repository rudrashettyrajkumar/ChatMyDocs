import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import * as authApi from '../api/auth'
import { ApiError } from '../api/types'
import type { AuthUser } from '../api/types'
import { forgetUnrememberedKey } from '../lib/ai'
import { requestSample } from '../lib/sample-request'
import { clearToken, getToken, handleUnauthorized, setToken, setUnauthorizedHandler } from '../lib/auth-token'

type AuthState = {
  user: AuthUser | null
  /** True until the initial token check resolves — gate the app on this so a
   *  logged-in refresh doesn't flash the landing page. */
  initializing: boolean
  login: (email: string, password: string) => Promise<void>
  register: (email: string, password: string, name?: string) => Promise<void>
  /** A throwaway account with the sample document, so visitors can try it at once. */
  startDemo: () => Promise<void>
  logout: () => void
}

const Ctx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [initializing, setInitializing] = useState(true)

  const logout = useCallback(() => {
    clearToken()
    forgetUnrememberedKey()
    setUser(null)
  }, [])

  // Any 401 anywhere (expired token) drops us back to signed-out.
  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null))
  }, [])

  // On boot, if we hold a token, validate it by loading the profile.
  useEffect(() => {
    if (!getToken()) {
      setInitializing(false)
      return
    }
    authApi
      .fetchMe()
      .then(setUser)
      .catch((err) => {
        // Only a rejected token signs the user out, not an unreachable server.
        if (err instanceof ApiError && err.status === 401) handleUnauthorized()
      })
      .finally(() => setInitializing(false))
  }, [])

  const login = useCallback(async (email: string, password: string) => {
    const res = await authApi.login(email, password)
    setToken(res.access_token)
    setUser(res.user)
  }, [])

  const register = useCallback(async (email: string, password: string, name?: string) => {
    const res = await authApi.register(email, password, name)
    setToken(res.access_token)
    setUser(res.user)
  }, [])

  const startDemo = useCallback(async () => {
    requestSample()
    await register(`guest-${crypto.randomUUID()}@demo.local`, crypto.randomUUID(), 'Guest')
  }, [register])

  return (
    <Ctx.Provider value={{ user, initializing, login, register, startDemo, logout }}>{children}</Ctx.Provider>
  )
}

export function useAuth(): AuthState {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
