import { fetchJson } from '../../api/client.js';
import { aiJson, jobIsRunning } from './aiClient.js';

export const cancelBody = job => ({ revision: job.revision, run_number: job.cursor?.run_number ?? 0 });

const uncertainStart = error => !error.status || error.status === 408 || error.status >= 500;

export function startDialogJob(endpoint, body, receiptUrl) {
  const run = { key: body.request_key };
  async function findAcceptedJob() {
    for (const delay of [0, 300, 900]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      if (run.latest) return run.latest;
      try {
        const receipt = await fetchJson(receiptUrl, { signal: AbortSignal.timeout(2500) });
        if (receipt.job) return receipt.job;
      } catch (error) { if (!uncertainStart(error)) throw error; }
    }
    throw new Error('CP could not confirm whether the search started. Retry to check the same request.');
  }
  // Closing the dialog and a lost POST reply can both need the same read-only lookup.
  let lookup;
  run.receipt = () => {
    if (!lookup) lookup = findAcceptedJob().finally(() => { lookup = null; });
    return lookup;
  };
  run.accepted = aiJson(endpoint, body).catch(async failure => {
    if (run.latest) return run.latest;
    if (!uncertainStart(failure)) throw failure;
    try { return await run.receipt(); }
    catch (receiptError) { run.uncertain = true; throw receiptError; }
  }).then(job => {
    if (!(run.latest?.revision > job.revision)) run.latest = job;
    return run.latest;
  });
  return run;
}

export function cancelDialogJob(run) {
  if (!run) return Promise.resolve(null);
  if (!run.cancellation) {
    // A pending POST may have already committed. Either response can supply its ID.
    const accepted = run.latest ? Promise.resolve(run.latest) : Promise.any([run.accepted, run.receipt()]);
    run.cancellation = accepted.then(job => jobIsRunning(job)
      ? aiJson(`/api/ai/jobs/${encodeURIComponent(job.id)}/cancel`, cancelBody(job)) : job
    ).then(job => { run.latest = job; return job; }).catch(failure => {
      run.cancellation = null;
      throw failure instanceof AggregateError ? failure.errors.at(-1) : failure;
    });
  }
  return run.cancellation;
}
