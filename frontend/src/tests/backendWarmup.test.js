import { startBackendWarmup } from '../utils/backendWarmup'
import { ENV } from '../config/env.js'

jest.mock('../config/env.js', () => ({ ENV: { API_BASE_URL: '/api' } }))

const originalFetch = window.fetch

beforeEach(() => {
  jest.useFakeTimers()
  window.fetch = jest.fn().mockResolvedValue({ status: 204 })
})

afterEach(() => {
  ENV.API_BASE_URL = '/api'
  window.fetch = originalFetch
  jest.restoreAllMocks()
  jest.useRealTimers()
})

test('only the first visible page load wakes the backend, with no keepalive', async () => {
  const hidden = jest.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  startBackendWarmup()
  expect(window.fetch).not.toHaveBeenCalled()
  hidden.mockReturnValue(false)
  document.dispatchEvent(new Event('visibilitychange'))
  expect(window.fetch).toHaveBeenCalledWith('/api/warmup', expect.objectContaining({
    cache: 'no-store', credentials: 'omit',
  }))
  document.dispatchEvent(new Event('visibilitychange'))
  await jest.advanceTimersByTimeAsync(30 * 60 * 1000)
  expect(window.fetch).toHaveBeenCalledTimes(1)
})

test('a visible page starts immediately and tolerates a failed request', async () => {
  ENV.API_BASE_URL = 'https://backend.example/api/'
  window.fetch.mockRejectedValueOnce(new TypeError('offline'))
  startBackendWarmup()
  expect(window.fetch.mock.calls[0][0]).toBe('https://backend.example/api/warmup')
  await jest.runAllTimersAsync()
  expect(window.fetch).toHaveBeenCalledTimes(1)
})

test('a stalled warmup is aborted without retrying', async () => {
  window.fetch.mockImplementation(() => new Promise(() => {}))
  startBackendWarmup()
  const { signal } = window.fetch.mock.calls[0][1]
  expect(signal.aborted).toBe(false)
  await jest.advanceTimersByTimeAsync(60000)
  expect(signal.aborted).toBe(true)
  expect(window.fetch).toHaveBeenCalledTimes(1)
})
