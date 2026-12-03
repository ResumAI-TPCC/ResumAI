import {
  analyzeResume,
  matchResumeWithJob,
  optimizeResume,
  uploadResume,
  ErrorTypes,
} from '../utils/api'

jest.mock('../config/env.js', () => ({
  ENV: { API_BASE_URL: 'http://test/api' },
}))

const originalFetch = globalThis.fetch
const originalXHR = globalThis.XMLHttpRequest
const analysis = { suggestions: [{ category: 'content', title: 'Add evidence' }] }
const match = { match_score: 85, match_breakdown: {}, suggestions: [] }
const optimized = { encoded_file: 'JVBERi0xLjQ=' }

function response(status, body) {
  return { ok: status >= 200 && status < 300, status, json: jest.fn().mockResolvedValue(body) }
}

const ok = (data) => response(200, { code: 200, status: 'ok', data })
const accepted = (jobId) => response(202, { code: 202, status: 'ok', data: { job_id: jobId } })
const job = (status, result = null) => ok({ status, result })

const resumeOperations = [
  ['analyze', () => analyzeResume(' session-1 '), '/resumes/analyze', { session_id: 'session-1' }, analysis],
  ['match', () => matchResumeWithJob('session-1', 'API engineer', 'Engineer', 'Example'), '/resumes/match',
    { session_id: 'session-1', job_description: 'API engineer', job_title: 'Engineer', company_name: 'Example' }, match],
  ['optimize', () => optimizeResume('session-1'), '/resumes/optimize',
    { session_id: 'session-1', job_description: '', template: 'modern' }, optimized],
]

beforeEach(() => {
  jest.useFakeTimers()
  globalThis.fetch = jest.fn()
})

afterEach(() => {
  jest.useRealTimers()
  jest.restoreAllMocks()
  globalThis.fetch = originalFetch
  globalThis.XMLHttpRequest = originalXHR
})

describe('request-based resume APIs', () => {
  test.each(resumeOperations)('%s returns a 200 result without any polling', async (_name, invoke, path, payload, data) => {
    fetch.mockResolvedValueOnce(ok(data))

    await expect(invoke()).resolves.toEqual({ status: 'ok', data })

    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledWith(`http://test/api${path}`, expect.objectContaining({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: expect.any(AbortSignal),
    }))
    expect(jest.getTimerCount()).toBe(0)
  })

  test.each(resumeOperations)('%s accepts a legacy 202 only during rollout', async (_name, invoke, _path, _payload, data) => {
    fetch.mockResolvedValueOnce(accepted('legacy-job')).mockResolvedValueOnce(job('completed', data))

    await expect(invoke()).resolves.toEqual({ status: 'ok', data })

    expect(fetch).toHaveBeenCalledTimes(2)
    expect(fetch).toHaveBeenLastCalledWith('http://test/api/jobs/legacy-job', expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(fetch.mock.calls.filter(([, options]) => options.method === 'POST')).toHaveLength(1)
    expect(jest.getTimerCount()).toBe(0)
  })

  test('legacy pending jobs poll until completed without resubmitting the operation', async () => {
    fetch.mockResolvedValueOnce(accepted('legacy-job'))
      .mockResolvedValueOnce(job('processing'))
      .mockResolvedValueOnce(job('completed', analysis))

    const result = analyzeResume('session-1')
    await jest.advanceTimersByTimeAsync(2000)

    await expect(result).resolves.toEqual({ status: 'ok', data: analysis })
    expect(fetch).toHaveBeenCalledTimes(3)
    expect(fetch.mock.calls.filter(([, options]) => options.method === 'POST')).toHaveLength(1)
  })

  test('legacy job failure is surfaced', async () => {
    fetch.mockResolvedValueOnce(accepted('legacy-job')).mockResolvedValueOnce(ok({ status: 'failed', error: 'Model unavailable' }))

    await expect(analyzeResume('session-1')).rejects.toMatchObject({ message: 'Model unavailable', type: ErrorTypes.SERVER_ERROR })
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  test.each([
    [400, ErrorTypes.CLIENT_ERROR],
    [404, ErrorTypes.CLIENT_ERROR],
    [422, ErrorTypes.CLIENT_ERROR],
    [429, ErrorTypes.SERVER_ERROR],
    [503, ErrorTypes.SERVER_ERROR],
    [504, ErrorTypes.TIMEOUT_ERROR],
  ])('HTTP %s keeps the server message and never automatically retries the POST', async (status, type) => {
    fetch.mockResolvedValueOnce(response(status, { detail: 'Specific service error' }))

    await expect(analyzeResume('session-1')).rejects.toMatchObject({ message: 'Specific service error', type })
    await jest.advanceTimersByTimeAsync(270000)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('FastAPI validation details remain readable', async () => {
    fetch.mockResolvedValueOnce(response(422, { detail: [{ msg: 'Session is required' }, { msg: 'Invalid template' }] }))
    await expect(optimizeResume('session-1')).rejects.toThrow('Session is required Invalid template')
  })

  test('an HTML upstream error is classified by its HTTP status', async () => {
    fetch.mockResolvedValueOnce({ ok: false, status: 503, json: jest.fn().mockRejectedValue(new SyntaxError('HTML')) })
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ message: 'Request failed with status 503', type: ErrorTypes.SERVER_ERROR })
  })

  test('a network failure is classified and is not retried', async () => {
    fetch.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ type: ErrorTypes.NETWORK_ERROR })
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(jest.getTimerCount()).toBe(0)
  })

  test('invalid JSON is a server response error', async () => {
    fetch.mockResolvedValueOnce({ ok: true, status: 200, json: jest.fn().mockRejectedValue(new SyntaxError('Invalid JSON')) })
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ type: ErrorTypes.SERVER_ERROR, message: 'Invalid response format from server' })
  })

  test.each([
    null,
    {},
    { code: 200, status: 'error', data: analysis },
    { code: 202, status: 'ok', data: analysis },
    { code: 200, status: 'ok', data: null },
    { code: 200, status: 'ok', data: [] },
    { code: 200, status: 'ok', data: { job_id: 'not-a-202' } },
  ])('rejects a malformed 200 response without polling: %j', async (body) => {
    fetch.mockResolvedValueOnce(response(200, body))
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ type: ErrorTypes.SERVER_ERROR })
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test.each([undefined, '', '   ', 123])('rejects a 202 response with an invalid job id: %j', async (jobId) => {
    fetch.mockResolvedValueOnce(accepted(jobId))
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ type: ErrorTypes.SERVER_ERROR })
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('an unknown legacy state fails instead of polling indefinitely', async () => {
    fetch.mockResolvedValueOnce(accepted('legacy-job')).mockResolvedValueOnce(job('unknown'))
    await expect(analyzeResume('session-1')).rejects.toMatchObject({ type: ErrorTypes.SERVER_ERROR })
    expect(jest.getTimerCount()).toBe(0)
  })

  test('an empty session is rejected before sending a request', async () => {
    await expect(analyzeResume('   ')).rejects.toMatchObject({ type: ErrorTypes.VALIDATION_ERROR })
    expect(fetch).not.toHaveBeenCalled()
  })
})

describe('one 270-second LLM deadline and cancellation', () => {
  test('a hung fetch is aborted at 270 seconds, not the upload timeout', async () => {
    fetch.mockImplementationOnce(() => new Promise(() => {}))
    const pending = analyzeResume('session-1')
    const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.TIMEOUT_ERROR })
    const signal = fetch.mock.calls[0][1].signal

    await jest.advanceTimersByTimeAsync(269999)
    expect(signal.aborted).toBe(false)
    await jest.advanceTimersByTimeAsync(1)

    await rejected
    expect(signal.aborted).toBe(true)
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(jest.getTimerCount()).toBe(0)
  })

  test('receiving headers does not reset or clear the deadline while JSON is pending', async () => {
    let receiveHeaders
    fetch.mockImplementationOnce(() => new Promise((resolve) => { receiveHeaders = resolve }))
    const pending = analyzeResume('session-1')
    const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.TIMEOUT_ERROR })
    const signal = fetch.mock.calls[0][1].signal
    await jest.advanceTimersByTimeAsync(200000)

    receiveHeaders({ ok: true, status: 200, json: () => new Promise(() => {}) })
    await jest.advanceTimersByTimeAsync(69999)
    expect(signal.aborted).toBe(false)
    await jest.advanceTimersByTimeAsync(1)

    await rejected
    expect(signal.aborted).toBe(true)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('a legacy poll body shares the original request deadline', async () => {
    fetch.mockResolvedValueOnce(accepted('legacy-job'))
      .mockResolvedValueOnce({ ok: true, status: 200, json: () => new Promise(() => {}) })
    const pending = analyzeResume('session-1')
    const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.TIMEOUT_ERROR })
    await jest.advanceTimersByTimeAsync(270000)

    await rejected
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(fetch.mock.calls[1][1].signal.aborted).toBe(true)
  })

  test('a pre-cancelled caller does not send a POST', async () => {
    const controller = new AbortController()
    controller.abort()
    await expect(analyzeResume('session-1', controller)).rejects.toMatchObject({ type: ErrorTypes.CANCELLED })
    expect(fetch).not.toHaveBeenCalled()
  })

  test.each(['fetch', 'body'])('caller cancellation rejects during %s without waiting for the deadline', async (phase) => {
    const controller = new AbortController()
    if (phase === 'fetch') fetch.mockImplementationOnce(() => new Promise(() => {}))
    else fetch.mockResolvedValueOnce({ ok: true, status: 200, json: () => new Promise(() => {}) })

    const pending = analyzeResume('session-1', controller)
    const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.CANCELLED })
    await jest.advanceTimersByTimeAsync(0)
    controller.abort()

    await rejected
    expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
    expect(jest.getTimerCount()).toBe(0)
  })

  test('cancelling during legacy polling sleep prevents another GET', async () => {
    const controller = new AbortController()
    fetch.mockResolvedValueOnce(accepted('legacy-job')).mockResolvedValueOnce(job('pending'))
    const pending = analyzeResume('session-1', controller)
    const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.CANCELLED })
    await jest.advanceTimersByTimeAsync(0)
    controller.abort()
    await rejected
    await jest.advanceTimersByTimeAsync(2000)
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(jest.getTimerCount()).toBe(0)
  })

  test('success detaches the external abort listener and clears the timeout', async () => {
    const controller = new AbortController()
    const addListener = jest.spyOn(controller.signal, 'addEventListener')
    const removeListener = jest.spyOn(controller.signal, 'removeEventListener')
    fetch.mockResolvedValueOnce(ok(analysis))
    await analyzeResume('session-1', controller)

    expect(removeListener).toHaveBeenCalledWith('abort', addListener.mock.calls[0][1])
    expect(jest.getTimerCount()).toBe(0)
  })
})

test('file uploads retain their separate 60-second timeout', async () => {
  const listeners = {}
  const xhr = {
    upload: { addEventListener: jest.fn() },
    addEventListener: jest.fn((name, callback) => { listeners[name] = callback }),
    open: jest.fn(),
    send: jest.fn(),
    abort: jest.fn(() => listeners.abort()),
  }
  globalThis.XMLHttpRequest = jest.fn(() => xhr)
  const pending = uploadResume(new File(['resume'], 'resume.pdf', { type: 'application/pdf' }))
  const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.TIMEOUT_ERROR })

  await jest.advanceTimersByTimeAsync(59999)
  expect(xhr.abort).not.toHaveBeenCalled()
  await jest.advanceTimersByTimeAsync(1)
  await rejected
  expect(xhr.open).toHaveBeenCalledWith('POST', 'http://test/api/resumes/')
  expect(xhr.abort).toHaveBeenCalledTimes(1)
})
