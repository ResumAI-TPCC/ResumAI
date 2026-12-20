import { withRequestTimeout } from './requestTimeout'

// Only the backend can declare an interruption. Never replay on a network
// error, client timeout, ordinary job failure or expired result.
export async function recoverJob(poll, jobId, url, body, controller = new AbortController()) {
  let id = jobId
  for (;;) {
    try {
      return await poll(id)
    } catch (err) {
      if (err.code !== 'JOB_INTERRUPTED' || controller.signal.aborted ||
          !window.confirm('This job was interrupted. Retry it now? This may use another AI request.')) {
        throw err
      }
    }
    id = await withRequestTimeout(controller, async signal => {
      const response = await fetch(url, {
        method: 'POST', signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, retry_of: id }),
      })
      if (!response.ok) throw new Error('Retry was not accepted. Check the original job.')
      return (await response.json()).data?.job_id
    })
    if (!id) throw new Error('Missing retry job ID.')
  }
}
