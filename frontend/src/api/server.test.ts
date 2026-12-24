// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const ok = () => new Response(JSON.stringify({ status: 'ok' }), { status: 200 })
let server: typeof import('./server')

beforeEach(async () => {
  vi.useFakeTimers()
  vi.resetModules()
  server = await import('./server')
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('waits for a sleeping server, then sends the request once', async () => {
  const started = Date.now()
  const fetchMock = vi.fn(async (url: string) => {
    if (!url.endsWith('/livez')) return new Response('{}', { status: 200 })
    if (Date.now() - started < 60_000) return new Response('<html>starting</html>', { status: 502 })
    return ok()
  })
  vi.stubGlobal('fetch', fetchMock)
  const request = server.apiFetch('/thing')
  await vi.advanceTimersByTimeAsync(5_000)
  expect(server.getServerState()).toBe('waking')
  await vi.advanceTimersByTimeAsync(60_000)
  expect((await request).status).toBe(200)
  expect(server.getServerState()).toBe('ready')
  expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('/thing'))).toHaveLength(1)
})

it('never shows the notice when the server answers at once', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ok()))
  const seen: string[] = []
  server.onServerState(() => seen.push(server.getServerState()))
  await server.apiFetch('/thing')
  await vi.advanceTimersByTimeAsync(10_000)
  expect(seen).toEqual([])
})

it('gives up after three minutes and recovers on the next try', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('refused'))))
  const failed = expect(server.apiFetch('/thing')).rejects.toThrow(/not responding/)
  await vi.advanceTimersByTimeAsync(190_000)
  await failed
  expect(server.getServerState()).toBe('down')
  vi.stubGlobal('fetch', vi.fn(async () => ok()))
  expect(await server.serverReady()).toBe(true)
  expect(server.getServerState()).toBe('ready')
})
