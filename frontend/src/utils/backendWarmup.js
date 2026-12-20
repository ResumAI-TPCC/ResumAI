import { ENV } from '../config/env.js'
import { withRequestTimeout } from './requestTimeout'

export function startBackendWarmup() {
  if (document.hidden) {
    document.addEventListener('visibilitychange', startBackendWarmup, { once: true })
    return
  }

  const url = ENV.API_BASE_URL.replace(/\/+$/, '') + '/warmup'
  void withRequestTimeout(new AbortController(), signal =>
    fetch(url, { signal, cache: 'no-store', credentials: 'omit' })
  ).catch(() => {
    // Best effort only. User requests run independently and report their own errors.
  })
}
