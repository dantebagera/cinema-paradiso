import Button from '../../components/ui/Button.jsx';
import FormField, { Select } from '../../components/ui/FormField.jsx';
import { Pause, Play, Square, WandSparkles } from 'lucide-react';
import { formatCount } from '../../utils/appUtils.js';
import IPTVMetadataProgress from './IPTVMetadataProgress.jsx';

function lastHeartbeat(timestamp) {
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - Number(timestamp)));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

function IPTVEnrichmentOverview({ worker, workerLabel, syncing, onRetryProjection }) {
  if (!worker) return null;
  const sources = Number(worker.sources || 0);
  const matches = worker.matches || {};
  const pending = Math.min(sources, Number(worker.automatic_remaining || 0));
  const handled = sources - pending;
  const projection = worker.projection || {};
  return <>
    <div className="iptv-enrichment-progress">
      <IPTVMetadataProgress label="IPTV first-pass progress" processed={handled} total={sources}
        description="listings processed" remainingLabel="left to process"
        segments={[[ 'is-accepted', 'processed', handled ]]} />
      <div className="iptv-progress-facts">
        <span>Accepted matches <strong>{formatCount(Number(matches['matched-auto'] || 0) + Number(matches['matched-manual'] || 0))}</strong></span>
        <span>No verified match <strong>{formatCount(matches.unmatched || 0)}</strong></span>
        <span>Uncertain matches <strong>{formatCount(matches.ambiguous || 0)}</strong></span>
        <span>Category unknown <strong>{formatCount(worker.classification_review || 0)}</strong></span>
        <span>Technical failures <strong>{formatCount(matches['error-terminal'] || 0)}</strong></span>
        {Number(matches['error-retryable'] || 0) > 0 && <span>Retryable errors <strong>{formatCount(matches['error-retryable'])}</strong></span>}
        <span>Distinct TMDB movies <strong>{formatCount(worker.distinct_tmdb_movies || 0)}</strong></span>
        <span>Worker checkpoint <strong>{formatCount(worker.checkpoint || 0)}</strong></span>
        <span>Counter revision <strong>{formatCount(worker.summary_revision || 0)}</strong></span>
        <span>{worker.heartbeat_at ? `Last heartbeat ${lastHeartbeat(worker.heartbeat_at)}` : 'Worker has not started yet'}</span>
        {worker.status_stale && <span>Status refresh delayed. Showing the last exact totals.</span>}
      </div>
    </div>
    {projection.state === 'running' && <div className="iptv-enrichment-progress">
      <IPTVMetadataProgress label="Provider movie preparation" processed={projection.processed || 0}
        total={projection.total || 0} description="sources prepared" segments={[[ 'is-live', 'prepared', projection.processed || 0 ]]} />
    </div>}
    <div className="iptv-stage-grid">
      <article><span>Provider sync</span><strong>{syncing ? 'Syncing provider catalog…' : `${formatCount(sources)} available sources`}</strong>
        <small>Provider catalogue and playback.</small></article>
      <article><span>Local projection</span><strong>{projection.state || 'not started'}</strong>
        <small>{formatCount(projection.processed || 0)} of {formatCount(projection.total || 0)} prepared · {formatCount(projection.published || 0)} browseable</small>
        {['failed', 'not-started'].includes(projection.state) && <Button type="button" 
          onClick={onRetryProjection}>Retry projection</Button>}</article>
      <article><span>First-pass worker</span><strong>{workerLabel}</strong>
        <small>{worker.retry_reason || worker.worker_error || 'Progress is saved for this provider.'}</small></article>
    </div>
  </>;
}

function UsageEstimate({ count, requests, stage }) {
  if (!Number.isFinite(count)) return null;
  return <p>{formatCount(count)} {count === 1 ? 'listing' : 'listings'} {stage} · Up to {formatCount(requests)} first-pass ChatGPT {requests === 1 ? 'request' : 'requests'}. Local matches can reduce usage. Retries may use additional requests.</p>;
}

function AutomaticMaintenance({ worker, current, control, onControl }) {
  if (!worker) return null;
  const enabled = Boolean(worker.automatic_maintenance_enabled);
  const handoff = worker.maintenance_handoff;
  const job = handoff?.job;
  const remaining = worker.automatic_remaining;
  const count = job?.total ?? handoff?.selected_count;
  const selected = ['pending', 'linked', 'empty'].includes(handoff?.state);
  const reason = job?.wait_reason || handoff?.wait_reason;
  const waiting = {
    bulk_job_already_active: 'Waiting for the current matching job to finish.',
    bulk_apply_active: 'Waiting for saved matches to finish applying.',
    iptv_projection_in_progress: 'Waiting for the provider catalog to finish preparing.',
    bulk_configuration_changed: 'AI settings changed since this run started. Review the remaining listings in Maintenance.',
    bulk_protocol_changed: 'Matching was updated since this run started. Review the remaining listings in Maintenance.',
    integration_missing: 'Set up the IPTV TMDB credential in Settings.',
    consent_required: 'Check account permission and IPTV title sharing in AI Settings.',
    model_required: 'Choose a ChatGPT model in AI Settings.',
    matching_status_unavailable: 'Matching status is unavailable for the selected ChatGPT account.',
  };
  return <div>
    <div className="iptv-metadata-actions">
      <FormField label="Automatic Maintenance matching"><Select value={enabled ? 'on' : 'off'}
        disabled={!current || Boolean(control)} onChange={event => onControl('automatic-maintenance', event.target.value === 'on')}>
        <option value="off">Off</option><option value="on">On</option>
      </Select></FormField>
    </div>
    {!enabled && <p>Enrichment uses 0 ChatGPT requests. Turn On to match unresolved listings automatically after this provider’s next run.</p>}
    {enabled && <>
      {(!selected || remaining > 0) && <UsageEstimate count={remaining} requests={Math.ceil(remaining / 100)} stage="left in enrichment" />}
      {selected && (count === 0 ? <p>No listings from this run need Maintenance. Zero ChatGPT requests.</p> :
        <UsageEstimate count={count} requests={job?.estimated_requests ?? Math.ceil(count / 100)} stage="from the completed enrichment run" />)}
      {job && <>
        <IPTVMetadataProgress label="Automatic Maintenance matching progress" processed={job.processed} total={job.total}
          description="listings processed" segments={[[ 'is-accepted', 'processed', job.processed ]]} />
        <p>Checked by CP {formatCount(job.local_checked)} · ChatGPT requests used {formatCount(job.requests_used)}</p>
      </>}
      {['account_disconnected', 'chatgpt_reconnect'].includes(reason) ?
        <p role="status">Waiting for ChatGPT reconnect. Reconnect the original account in <a href="/settings">AI Settings</a>.</p> :
        reason ? <p role="status">{job?.message || waiting[reason] || 'Matching is waiting: ' + reason.replaceAll('_', ' ')}</p> :
          job ? <p role="status">{job.message || job.state}</p> :
            handoff?.state === 'pending' && <p role="status">Waiting to start Maintenance matching.</p>}
    </>}
  </div>;
}

export default function IPTVEnrichmentPanel({ worker, current, syncing, settings, control, controlError,
  statusError, onControl, onRetryProjection, onRefresh }) {
  const state = worker?.state || 'idle';
  const running = ['starting', 'running', 'pausing', 'cancelling'].includes(state);
  const waiting = state === 'waiting-capacity';
  const paused = state === 'paused';
  const restart = state === 'awaiting-continuation' || worker?.restart_confirmation_required;
  const startRequested = ['start', 'resume'].includes(control);
  const hasWork = Number(worker?.automatic_remaining || 0) > 0;
  const crashed = state === 'crashed';
  const canStart = current && !syncing && settings?.tmdb_configured && worker?.projection?.state === 'complete';
  const workerLabel = state === 'complete' ? (hasWork ? 'Ready to continue' : 'First pass complete') : state;
  const canPause = ['starting', 'running'].includes(state) || startRequested;
  const canCancel = running || paused || waiting || restart || startRequested || control === 'pause';

  return <section className="iptv-enrichment-panel" aria-label="Enrich Metadata">
    <p>CP classifies sources and looks up eligible films using provider and TMDB evidence.</p>
    {!worker && !statusError && <p role="status">Loading provider enrichment status…</p>}
    <IPTVEnrichmentOverview worker={worker} workerLabel={workerLabel} syncing={syncing} onRetryProjection={onRetryProjection} />
    <AutomaticMaintenance worker={worker} current={current} control={control} onControl={onControl} />
    <div className="iptv-worker-controls iptv-dashboard-controls">
      {startRequested && <Button variant="primary" type="button"  disabled>
        <WandSparkles size={15} /> Starting enrichment…</Button>}
      {!control && !running && !paused && !waiting && !restart && !crashed && state !== 'complete' &&
        <Button variant="primary" type="button"  disabled={!canStart} onClick={() => onControl('start')}>
          <WandSparkles size={15} /> Start enrichment</Button>}
      {!control && (restart || crashed || (state === 'complete' && hasWork)) &&
        <Button variant="primary" type="button"  disabled={!canStart} onClick={() => onControl('resume')}>
          <Play size={15} /> Continue enrichment</Button>}
      {!control && paused && !restart && <Button variant="primary" type="button" 
        disabled={!canStart} onClick={() => onControl('resume')}><Play size={15} /> Resume</Button>}
      {canPause && <Button type="button"  disabled={Boolean(control)}
        onClick={() => onControl('pause')}><Pause size={15} /> Pause</Button>}
      {canCancel && <Button type="button"  disabled={Boolean(control)}
        onClick={() => onControl('cancel')}><Square size={15} /> Cancel future work</Button>}
      {control === 'pause' && <span role="status">Pausing enrichment…</span>}
      {control === 'cancel' && <span role="status">Cancelling future work…</span>}
      {statusError && <Button type="button"  onClick={onRefresh}>Refresh IPTV status</Button>}
    </div>
    {!worker?.automatic_maintenance_enabled && !control && current && !syncing && state === 'complete' && !hasWork && !restart &&
      <p role="status">The first pass is complete. Review unmatched listings in Maintenance → IPTV.</p>}
    {(statusError || controlError) && <p role="alert">{controlError || statusError}</p>}
  </section>;
}
