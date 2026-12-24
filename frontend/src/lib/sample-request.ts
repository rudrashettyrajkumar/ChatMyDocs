/** Asks the workspace to load the sample document when it opens. Kept in
 * sessionStorage because signing in redirects before a navigation state could be set. */
const KEY = 'docchat_load_sample'

export const requestSample = (): void => sessionStorage.setItem(KEY, '1')

/** True once per request. */
export function takeSampleRequest(): boolean {
  const requested = sessionStorage.getItem(KEY) !== null
  sessionStorage.removeItem(KEY)
  return requested
}
