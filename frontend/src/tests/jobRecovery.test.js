import { recoverJob } from '../utils/jobRecovery'
import { pollJobResult } from '../utils/api'
jest.mock('../config/env.js', () => ({ ENV: { API_BASE_URL: '/api' } }))

test('slow jobs keep polling the same ID and remove the notice on completion', async () => {
  jest.useFakeTimers()
  const original = global.fetch
  const start = Date.now()
  global.fetch = jest.fn(async () => ({
    ok: true, status: 200,
    json: async () => ({data: Date.now() - start < 130000
      ? {status:'processing'} : {status:'completed', result:'done'}}),
  }))
  try {
    const result = pollJobResult('slow')
    await jest.advanceTimersByTimeAsync(125000)
    expect(document.querySelector('[role=status]')).toBeTruthy()
    await jest.advanceTimersByTimeAsync(15000)
    expect(await result).toBe('done')
    expect(document.querySelector('[role=status]')).toBeNull()
    expect(global.fetch.mock.calls.every(([url]) => url.endsWith('/jobs/slow'))).toBe(true)
  } finally {
    global.fetch = original
    jest.useRealTimers()
  }
})

test('only explicit confirmation resubmits an interrupted job', async () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  const original = global.fetch
  global.fetch = jest.fn().mockResolvedValue({ok: true, json: async () => ({data: {job_id: 'child'}})})
  const interrupted = Object.assign(new Error('interrupted'), {code: 'JOB_INTERRUPTED'})
  const poll = jest.fn().mockRejectedValueOnce(new Error('timeout'))
    .mockRejectedValueOnce(interrupted).mockRejectedValueOnce(interrupted).mockResolvedValue('done')
  const run = () => recoverJob(poll, 'parent', '/analyze', {session_id: 's'})
  try {
    await expect(run()).rejects.toThrow('timeout')
    expect(confirm).not.toHaveBeenCalled()
    await expect(run()).rejects.toThrow('interrupted')
    expect(global.fetch).not.toHaveBeenCalled()
    expect(await run()).toBe('done')
    expect(JSON.parse(global.fetch.mock.calls[0][1].body)).toEqual({session_id:'s', retry_of:'parent'})
    expect(poll).toHaveBeenLastCalledWith('child')
  } finally {
    global.fetch = original
    confirm.mockRestore()
  }
})
