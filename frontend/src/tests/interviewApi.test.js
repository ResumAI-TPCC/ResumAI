import { ErrorTypes } from '../utils/api'
import { startInterview, submitInterviewAnswer } from '../utils/interviewApi'

jest.mock('../config/env.js', () => ({
  ENV: { API_BASE_URL: 'http://test/api' },
}))

const originalFetch = globalThis.fetch
const context = { session_id: 'session-1', job_description: 'Python API engineer' }
const answer = { interview_id: 'mock-123', question_id: 'q1', answer: 'I built a Python API.' }
const questionResult = {
  interview_id: 'mock-123',
  questions: [{ id: 'q1', type: 'self_intro', label: 'Self Introduction', question: 'Please introduce yourself.', focus_areas: ['role fit'] }],
}
const feedbackResult = {
  question_id: 'q1', score: 80,
  strengths: ['Relevant example'], weaknesses: ['Add more detail'], suggestions: ['Use STAR'],
  improved_answer: 'Improved answer', jd_alignment: 'Good alignment',
  scoring_breakdown: { relevance: 24, specificity: 20, structure: 16, impact: 12, communication: 8 },
}

function response(status, data) {
  return { ok: status >= 200 && status < 300, status, json: jest.fn().mockResolvedValue({ code: status, status: 'ok', data }) }
}

beforeEach(() => {
  jest.useFakeTimers()
  globalThis.fetch = jest.fn()
})

afterEach(() => {
  jest.useRealTimers()
  globalThis.fetch = originalFetch
})

test('interview start consumes HTTP 200 and preserves normalized question data without polling', async () => {
  fetch.mockResolvedValueOnce(response(200, questionResult))

  const result = await startInterview(context)

  expect(result).toMatchObject({ interview_id: 'mock-123', questions: [{ id: 'q1', prompt: 'Please introduce yourself.', label: 'Self Introduction' }] })
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenCalledWith('http://test/api/interviews/start', expect.objectContaining({
    method: 'POST', signal: expect.any(AbortSignal),
    body: JSON.stringify({ ...context, job_title: '', company_name: '', question_count: 5 }),
  }))
  expect(jest.getTimerCount()).toBe(0)
})

test('interview answer consumes HTTP 200 and preserves feedback and session context without polling', async () => {
  fetch.mockResolvedValueOnce(response(200, questionResult)).mockResolvedValueOnce(response(200, feedbackResult))
  await startInterview(context)

  await expect(submitInterviewAnswer(answer)).resolves.toEqual(feedbackResult)

  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch).toHaveBeenLastCalledWith('http://test/api/interviews/answer', expect.objectContaining({ method: 'POST' }))
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toMatchObject({
    ...answer, session_id: 'session-1', job_description: 'Python API engineer',
    question: 'Please introduce yourself.', question_type: 'self_intro', focus_areas: ['role fit'],
  })
  expect(jest.getTimerCount()).toBe(0)
})

test('legacy interview start uses a GET only when the POST returned 202', async () => {
  fetch.mockResolvedValueOnce(response(202, { job_id: 'start-job' }))
    .mockResolvedValueOnce(response(200, { status: 'completed', result: questionResult }))

  await expect(startInterview(context)).resolves.toMatchObject({ interview_id: 'mock-123' })

  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls[1][0]).toBe('http://test/api/jobs/start-job')
})

test('legacy interview answer uses a GET only when the POST returned 202', async () => {
  fetch.mockResolvedValueOnce(response(200, questionResult))
    .mockResolvedValueOnce(response(202, { job_id: 'answer-job' }))
    .mockResolvedValueOnce(response(200, { status: 'completed', result: feedbackResult }))
  await startInterview(context)

  await expect(submitInterviewAnswer(answer)).resolves.toEqual(feedbackResult)

  expect(fetch).toHaveBeenCalledTimes(3)
  expect(fetch.mock.calls[2][0]).toBe('http://test/api/jobs/answer-job')
})

test.each([429, 503, 504])('interview start surfaces HTTP %s without resubmitting', async (status) => {
  fetch.mockResolvedValueOnce({ ok: false, status, json: async () => ({ detail: 'Please try later' }) })
  await expect(startInterview(context)).rejects.toMatchObject({
    message: 'Please try later', type: status === 504 ? ErrorTypes.TIMEOUT_ERROR : ErrorTypes.SERVER_ERROR,
  })
  expect(fetch).toHaveBeenCalledTimes(1)
})

test('interview answer shares the 270-second deadline through body parsing', async () => {
  fetch.mockResolvedValueOnce(response(200, questionResult))
    .mockResolvedValueOnce({ ok: true, status: 200, json: () => new Promise(() => {}) })
  await startInterview(context)
  const pending = submitInterviewAnswer(answer)
  const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.TIMEOUT_ERROR })

  await jest.advanceTimersByTimeAsync(270000)
  await rejected
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls[1][1].signal.aborted).toBe(true)
  expect(jest.getTimerCount()).toBe(0)
})

test('interview requests accept caller cancellation', async () => {
  const controller = new AbortController()
  fetch.mockImplementationOnce(() => new Promise(() => {}))
  const pending = startInterview(context, controller)
  const rejected = expect(pending).rejects.toMatchObject({ type: ErrorTypes.CANCELLED })
  controller.abort()
  await rejected
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
})

test('a malformed interview question response is rejected without polling', async () => {
  fetch.mockResolvedValueOnce(response(200, { interview_id: 'broken', questions: [] }))
  await expect(startInterview(context)).rejects.toThrow('Invalid mock interview response')
  expect(fetch).toHaveBeenCalledTimes(1)
})

test('malformed answer feedback is rejected without polling', async () => {
  fetch.mockResolvedValueOnce(response(200, questionResult)).mockResolvedValueOnce(response(200, { score: 'invalid' }))
  await startInterview(context)
  await expect(submitInterviewAnswer(answer)).rejects.toThrow('without a valid score')
  expect(fetch).toHaveBeenCalledTimes(2)
})

test('an unknown interview session does not send a request', async () => {
  await expect(submitInterviewAnswer({ ...answer, interview_id: 'missing' })).rejects.toThrow('Interview session not found')
  expect(fetch).not.toHaveBeenCalled()
})
