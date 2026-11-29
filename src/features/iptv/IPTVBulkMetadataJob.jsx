import Pagination from '../../components/Pagination.jsx';
import { Input, Select } from '../../components/ui/FormField.jsx';
import Button from '../../components/ui/Button.jsx';
import SectionTabs, { SectionTab } from '../../components/ui/SectionTabs.jsx';
import WorkspaceEmptyState from '../../components/WorkspaceEmptyState.jsx';
import { useEffect, useMemo, useState } from 'react';
import { ConfirmDialog } from '../../components/LibraryControls.jsx';
import { bulkJobActive, handoffWillRetry, jobIsRunning, requestKey } from '../ai/aiClient.js';
import useAIJob from '../ai/useAIJob.js';
import { formatCount } from '../../utils/appUtils.js';
import { fetchJson } from '../../api/client.js';
import IPTVMetadataProgress from './IPTVMetadataProgress.jsx';
import { ClassificationPreviewPanel, MatchProposalPanel } from './IPTVProposalPanels.jsx';
import { IPTV_MOVIE_CATEGORIES, IPTV_REVIEW_REASONS } from './iptvMovieFilters.js';

const resumable = ['paused', 'paused_budget', 'interrupted'];
const applyActive = ['running', 'stopping', 'interrupted'];
const phases = {
  queued: 'Waiting for a job slot',
  preparing: 'Checking listings with CP before ChatGPT',
  interpreting: 'Interpreting titles with ChatGPT',
  waiting_slot: 'Waiting for a ChatGPT request slot',
  connecting: 'Connecting to ChatGPT',
  retrieving: 'Waiting for the ChatGPT batch',
  matching: 'Verifying TMDB candidates',
  recovery_preparing: 'Gathering recovery evidence',
  recovery_comparing: 'Comparing remaining candidates',
  recovery_verifying: 'Verifying recovery selections',
  applying_verified: 'Applying verified matches',
  applying_categories: 'Saving categories',
  rechecking_search: 'Checking competing matches in TMDB',
  web_research: 'Searching the web for the remaining titles',
  web_verifying: 'Checking the researched movie identity against TMDB',
  backoff: 'ChatGPT is temporarily unavailable. Waiting before retrying.',
  interrupted: 'CP stopped. Resume to continue from the saved checkpoint.',
  completed: 'Matching session complete.',
  cancelled: 'Matching session cancelled. Saved results are available for review.',
};
const views = [
  ['pending_matches', 'Pending matches', 'No verified matches awaiting Apply.'],
  ['applied', 'Applied', 'No saved Apply receipts.'],
  ['needs_attention', 'Unresolved or Apply issues', 'No unresolved proposals or Apply issues.'],
  ['classifications', 'Classifications', 'No classification changes awaiting Apply.'],
];
const canApplyClassification = item => !item.locked && !item.match_manual_lock &&
  !item.catalog_stale && item.apply_state !== 'applied' && item.category !== item.previous_category &&
  item.category !== 'unclassified' && item.classification_confidence >= .9 &&
  ['categorized', 'unmatched', 'review'].includes(item.outcome);

function applySummary({ applied, locked, skipped, failed }) {
  return `${formatCount(applied)} applied · ${formatCount(locked)} locked · ${formatCount(skipped)} skipped · ${formatCount(failed)} failed`;
}

function scanScope(scope, queueLabel, playlists) {
  const { filters = {}, mode } = scope || {};
  const queue = queueLabel?.(filters.review_view, filters.review_scope);
  const selection = { explicit: 'Individually selected listings', page: 'One page selected',
    'all-filtered': 'All filtered listings' }[mode];
  const reason = IPTV_REVIEW_REASONS.find(([id]) => id === filters.review_reason)?.[1]
    || { unmatched: 'No match saved', review: 'Uncertain match', category_unknown: 'Category unknown' }[filters.review_reason];
  const category = IPTV_MOVIE_CATEGORIES.find(([id]) => id === filters.category)?.[1];
  const playlist = playlists?.find(item => String(item.id) === String(filters.playlist_id));
  return [queue, selection, reason, filters.q && `Search: ${filters.q}`,
    filters.category && `Category: ${category || filters.category}`,
    filters.playlist_id && (playlist ? `Playlist: ${playlist.name}` : `Playlist ID: ${filters.playlist_id}`)
  ].filter(Boolean).join(' · ');
}

function WebResearchAction({ endpoint, job, disabled, operation, generation }) {
  const [preview, setPreview] = useState(null);
  const [retry, setRetry] = useState(0);
  const version = [endpoint, job.revision, generation, retry].join('|');
  useEffect(() => {
    const controller = new AbortController();
    fetchJson(endpoint, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setPreview({ version, count: data.eligible_count }); })
      .catch(error => { if (!controller.signal.aborted) setPreview({ version, error: error.message }); });
    return () => controller.abort();
  }, [endpoint, version]);
  if (preview?.version !== version) return <small role="status">Checking which titles remain eligible for web research…</small>;
  if (preview.error) return <div className="iptv-bulk-actions"><span>Web research eligibility unavailable · {preview.error}</span>
    <Button type="button" onClick={() => setRetry(value => value + 1)}>Retry eligibility check</Button></div>;
  if (!preview.count) return null;
  return <div className="iptv-bulk-actions">
    <Button type="button" disabled={disabled} onClick={() => operation.mutate(endpoint, {
      expected_count: preview.count, revision: job.revision, request_key: requestKey(),
    }, { rememberJob: true }).catch(() => setRetry(value => value + 1))}>Search the web for remaining titles</Button>
    <span>{formatCount(preview.count)} eligible {preview.count === 1 ? 'title' : 'titles'} · Up to {formatCount(preview.count)} ChatGPT
      research {preview.count === 1 ? 'request' : 'requests'}, one per title.</span>
  </div>;
}

function CompletedScan({ jobId, providerId, onReactivate, ...props }) {
  const operation = useAIJob('iptv-bulk-history', providerId, { pinnedId: jobId, recoverStatus: true });
  const active = bulkJobActive(operation.job);
  useEffect(() => {
    if (active && !props.anotherScanActive) onReactivate();
  }, [active, props.anotherScanActive, onReactivate]);
  return <ScanPanel {...props} operation={operation} historical selectedCount={0} onResume={operation.continueJob} />;
}

export default function IPTVBulkMetadataJob(props) {
  const job = props.operation.job;
  const completedId = job?.bulk?.last_completed_id;
  return <section aria-label="ChatGPT matching" className="iptv-chatgpt-bulk">
    <ScanPanel key={job?.id || 'launch'} {...props} />
    {completedId && completedId !== job.id && <CompletedScan key={completedId} {...props}
      jobId={completedId} providerId={job.selection.domain_id} onReactivate={props.operation.rediscover}
      anotherScanActive={bulkJobActive(job)} />}
  </section>;
}

function ScanPanel({ operation, endpoint, providerName, canStart, selectedCount, onStart, onResume, historical, anotherScanActive,
  onManualMatch, onApplied,  projection, preparationCurrent, preparationError, resumeReady,
  selectionLoading, selectionError, onRetryReadiness, onRetrySelection, selectedQueue, savedQueueLabel, playlists }) {
  const [size, setSize] = useState('100');
  const [confirmation, setConfirmation] = useState(null);
  const [explicitReport, setExplicitReport] = useState(null);
  const [confirmedChoices, setConfirmedChoices] = useState({});
  const [showResults, setShowResults] = useState(false);
  const { job, error, busy, status, reviewView, reviewReason } = operation;
  const bulk = job?.bulk;
  const web = bulk?.web_research;
  const webEndpoint = job && `${endpoint}/${job.id}/web-research`;
  const searchRecheck = bulk?.search_recheck;
  const running = jobIsRunning(job);
  const reconnectWait = bulk?.wait_reason === 'chatgpt_reconnect';
  const waitingToRetry = handoffWillRetry(bulk?.wait_reason);
  const canResume = resumable.includes(job?.state) || bulk?.resume_after_sync;
  const refreshOnResume = bulk?.resume_after_sync || (canResume && bulk?.catalog_resume_supported &&
    projection?.source_generation !== bulk.catalog_generation);
  const needsCalls = job?.state === 'paused_budget';
  const current = status.state === 'ready';
  const apply = bulk?.apply;
  const applying = applyActive.includes(apply?.state);
  const automatic = bulk?.automatic;
  const recoveryEnabled = bulk?.recovery_enabled;
  const automaticApply = apply?.automatic;
  const remaining = Math.max(0, (bulk?.total || 0) - (bulk?.processed || 0));
  const jobLabel = job?.state !== 'completed' || (!historical && bulk.last_completed_id !== job.id) ?
    'Current scan' : historical ? 'Last completed scan' : 'Last scan results';
  const categoryCounts = bulk?.category_outcomes;
  const categoryLabel = categoryCounts?.saved > 0 && categoryCounts.saved === bulk.counts.categorized ? 'categories saved' :
    categoryCounts?.saved ? 'category outcomes' : 'category suggestions';
  const outcomeLabels = { verified: 'verified', unmatched: 'without a candidate', categorized: categoryLabel,
    review: 'unresolved by this scan', failed: 'failed' };
  const counts = job?.review_counts;
  const savedScope = scanScope(bulk?.selection_scope, savedQueueLabel, playlists);
  const pending = counts?.pending_matches || 0;
  const retryable = counts?.retry_failed || 0;
  const webRetryable = counts?.retry_web_failed || 0;
  const retryingWrites = confirmation?.scope === 'retry_failed' || confirmation?.scope === 'retry_web_failed';
  const phase = ['waiting_slot', 'connecting', 'retrieving'].includes(job?.progress_phase) &&
    bulk?.phase?.startsWith('recovery_') ? bulk.phase : job?.progress_phase || bulk?.phase;
  const windowEnd = Number(bulk?.local_window_end || 0);
  const batchSize = Number(job?.request?.titles_per_request || 100);
  const windowStart = windowEnd ? Math.floor((windowEnd - 1) / batchSize) * batchSize : 0;
  const prepared = Math.max(0, Math.min(windowEnd, Number(bulk?.local_checked || 0)) - windowStart);
  const validSize = Number.isInteger(Number(size)) && Number(size) >= 1 && Number(size) <= 100;
  const ceiling = validSize ? Math.ceil(selectedCount / Number(size)) : 0;
  const repairSize = Math.min(Number(size), 50);
  const maximumRequests = validSize ? Math.min(10000, 3 * (ceiling + 2 * Math.ceil(selectedCount / repairSize))) : 0;
  const actionsDisabled = !current || busy || running || applying;
  const onManualPlay = onManualMatch && !reviewView?.startsWith('outcome_') ? movie =>
    onManualMatch({ ...movie, review_play: true, review_account_id: job.selection.account_id }) : undefined;
  const attention = reviewView === 'needs_attention';
  const sameReview = job?.review_view === reviewView && (!attention || (job.review_reason || '') === reviewReason);
  const viewTotal = sameReview ? job.review_total ?? counts?.[reviewView] : 0;
  const viewPages = Math.max(1, Math.ceil((viewTotal || 0) / (job?.page_size || 20)));
  const reviewReady = sameReview && job.page === Math.min(operation.page, viewPages);
  const review = useMemo(() => ({
    proposals: (job?.results || []).map(row => ({ ...row, confidence: row.classification_confidence })),
  }), [job?.results]);
  const preparationNotice = preparationError ? <div role="alert" className="iptv-bulk-actions">
    <span>Could not check provider readiness: {preparationError}</span>
    <Button type="button"  onClick={onRetryReadiness}>Retry readiness</Button>
  </div> : !preparationCurrent ? <p role="status">Checking provider readiness…</p> :
    projection?.state === 'running' ? <p role="status">Preparing provider movies. See progress in IPTV Metadata.</p> :
    projection?.state !== 'complete' && <div role="alert" className="iptv-bulk-actions">
      <span>Provider movies are not ready. Check provider preparation in IPTV Metadata.</span>
      <Button type="button"  onClick={onRetryReadiness}>Retry readiness</Button>
    </div>;

  function recheckSearchLimits() {
    operation.mutate(`/api/ai/jobs/${job.id}/continue`, {
      revision: job.revision, request_key: requestKey(), recheck_search_limits: true,
    }, { rememberJob: true }).catch(() => {});
  }

  useEffect(() => {
    if (apply?.id && !automatic && !applyActive.includes(apply.state)) onApplied();
  }, [apply?.id, apply?.state, automatic, onApplied]);

  function chooseView(view) {
    operation.setReviewView(view);
    operation.setPage(1);
    setShowResults(true);
  }

  function confirmApply(scope, count) {
    setExplicitReport(null);
    setConfirmation({ scope, count, revision: job.revision, key: requestKey() });
  }

  async function applyConfirmed() {
    if (!confirmation || actionsDisabled) return;
    setConfirmation(null);
    await operation.mutate(`${endpoint}/${job.id}/apply`, {
      kind: 'match', scope: confirmation.scope, expected_revision: confirmation.revision,
      expected_count: confirmation.count, request_key: confirmation.key,
    }).catch(() => {});
  }

  async function controlApply(action) {
    await operation.mutate(`${endpoint}/${job.id}/apply/${apply.id}/${action}`,
      { expected_revision: job.revision, request_key: requestKey() }).catch(() => {});
  }

  async function applySelected(kind, ids) {
    setExplicitReport(null);
    try {
      const result = await operation.mutate(`${endpoint}/${job.id}/apply`, { kind, proposal_ids: ids });
      setExplicitReport(Object.fromEntries(Object.entries(result).map(([key, rows]) => [key, rows.length])));
      onApplied();
    } catch { /* The job hook displays the error and refreshes status. */ }
  }

  async function confirmWebCandidate(sourceKey, tmdbId) {
    try {
      const result = await operation.mutate(`${webEndpoint}/confirm`, { source_key: sourceKey, tmdb_id: tmdbId });
      if (result.movie_key) {
        setConfirmedChoices(previous => ({ ...previous, [sourceKey]: tmdbId }));
        onApplied();
      }
    } catch { /* The job hook reports the failure. */ }
  }

  return <>
    {!running && !canResume && !applying && selectedCount > 0 && <form role="region" aria-label="New matching session"
      className="iptv-enrichment-progress iptv-bulk-start" onSubmit={event => {
      event.preventDefault();
      if (validSize && ceiling <= 10000 && canStart && !busy && current) {
        setExplicitReport(null);
        onStart(Number(size));
      }
    }}>
      <div className="iptv-bulk-launch-row">
        <div className="iptv-bulk-launch-details">
          <strong>Match selected sources</strong>
          <span>Provider: {providerName} · Queue: {selectedQueue || 'Selected sources'}</span>
          <span>{formatCount(selectedCount)} selected {selectedCount === 1 ? 'source' : 'sources'}{validSize ? ` · ${formatCount(ceiling)} estimated first-pass ${ceiling === 1 ? 'request' : 'requests'}` : ''}</span>
          <label>Titles per ChatGPT request <Input type="number" min="1" max="100" step="1" required
            value={size} onChange={event => setSize(event.target.value)} /></label>
        </div>
        <Button variant="primary" type="submit"  disabled={!current || !canStart || busy || !validSize || ceiling > 10000}>
          Start matching
        </Button>
      </div>
      <p>Verified film matches apply automatically. Confident category changes are also saved as matching runs. Unresolved titles are available for review.
        The request ceiling is {formatCount(maximumRequests)}, including first-pass repairs.</p>
      {ceiling > 10000 && <p role="alert">Choose at least {Math.ceil(selectedCount / 10000)} titles per request or narrow the selection.</p>}
      {preparationNotice}
      {selectionError ? <div role="alert" className="iptv-bulk-actions">
        <span>Could not refresh selected sources: {selectionError}</span>
        <Button type="button"  onClick={onRetrySelection}>Retry selection</Button>
      </div> : selectionLoading && <p role="status">Refreshing selected sources…</p>}
    </form>}
    {!historical && !bulk && !selectedCount && current && <WorkspaceEmptyState size="compact" title="No saved scans"
      description="Select listings in Review list to start ChatGPT matching." />}
    {!historical && status.state === 'idle' && <WorkspaceEmptyState size="compact"
      title="Connect a ChatGPT account to view its saved scans." />}
    {bulk && (running || canResume || applying) && selectedCount > 0 && selectedCount !== bulk.total && <p role="status">
      The current session covers {formatCount(bulk.total)} listings. Finish or cancel it to start a session with the {formatCount(selectedCount)} selected listings.
    </p>}
    {error && <p role="alert">{error}</p>}
    {status.state === 'unavailable' && <p role="alert">{status.message}</p>}
    {status.state === 'reconnecting' && <p role="status">Reconnecting to job status… {status.lastAt ?
      `Last successful status ${new Date(status.lastAt).toLocaleTimeString()}.` : 'Waiting for the first successful status.'}</p>}
    {status.state === 'loading' && !bulk && <p role="status">{busy ? 'Starting matching session…' : 'Checking for a saved matching session…'}</p>}
    {bulk && <section aria-label={jobLabel} className="iptv-enrichment-progress">
      <div className="iptv-progress-heading"><strong>{jobLabel}</strong></div>
      <p>Provider: {providerName}{savedScope && ` · Scanned queue: ${savedScope}`}
        {bulk.scan_at > 0 && <> · <time dateTime={new Date(bulk.scan_at * 1000).toISOString()}>{new Date(bulk.scan_at * 1000).toLocaleString()}</time></>}</p>
      <IPTVMetadataProgress label="ChatGPT matching progress" processed={bulk.processed} total={bulk.total}
        description="sources processed" summary={job.state === 'completed' && `${formatCount(bulk.processed)} processed`}
        segments={Object.entries(outcomeLabels).map(([id, label]) =>
          [id === 'verified' ? 'is-accepted' : `is-${id}`, label, bulk.counts[id], () => chooseView(`outcome_${id}`)])} />
      {(categoryLabel === 'category outcomes' || categoryCounts?.stale > 0) && <p>
        {formatCount(categoryCounts.saved)} saved · {formatCount(categoryCounts.suggested)} suggestions · {formatCount(categoryCounts.stale)} stale suggestions</p>}
      {searchRecheck && <IPTVMetadataProgress label="TMDB recheck progress" processed={searchRecheck.processed}
        total={searchRecheck.total} description="search-limit listings rechecked" segments={[
          ['is-accepted', 'verified', searchRecheck.verified],
          ['is-review', 'still unresolved', searchRecheck.processed - searchRecheck.verified],
        ]} />}
      {web && <>
        <IPTVMetadataProgress label="Web research progress" processed={web.processed} total={web.total}
          description="titles checked by web research" segments={[
            ['is-accepted', 'verified by CP', web.verified],
            ['is-review', 'for review', Math.max(0, web.processed - web.verified - web.skipped)],
            ['is-failed', 'skipped', web.skipped],
          ]} />
        <p>{formatCount(web.requests)} ChatGPT web research {web.requests === 1 ? 'request' : 'requests'} used</p>
      </>}
      {job.state === 'completed' && automatic && !recoveryEnabled && !web && resumeReady &&
        <WebResearchAction endpoint={webEndpoint} job={job} operation={operation}
          generation={projection?.source_generation} disabled={actionsDisabled || anotherScanActive} />}
      {job.state === 'completed' && bulk.search_recheck_candidates > 0 && <div className="iptv-bulk-actions">
        <Button type="button"  onClick={recheckSearchLimits}
          disabled={actionsDisabled || anotherScanActive || !resumeReady}>
          Recheck {formatCount(bulk.search_recheck_candidates)} search-limit {bulk.search_recheck_candidates === 1 ? 'listing' : 'listings'} with TMDB
        </Button>
        <span>Uses saved title hints and verifies matches without new ChatGPT requests.</span>
        {preparationNotice}
      </div>}
      <div className="iptv-bulk-actions">
        <span>{formatCount(job.run_calls)} ChatGPT requests used · {bulk.from_enrichment
          ? `Estimated ${formatCount(bulk.estimated_first_pass_requests)} first-pass requests`
          : `${formatCount(job.inference_budget - job.run_calls)} of the approved ${formatCount(job.inference_budget)} remaining`} · {job.request.titles_per_request} titles per {automatic ? 'first-pass ' : ''}request</span>
        {(running || waitingToRetry) && <Button type="button"  disabled={!current || busy || bulk.pause_requested}
          onClick={operation.pause}>{web?.active ? 'Pause web research' : 'Pause matching'}</Button>}
        {canResume && !waitingToRetry && <Button variant="primary" type="button"  disabled={!current || busy || (applying && !automaticApply) || (needsCalls && !bulk.extra_calls) ||
          (bulk.catalog_resume_supported && !resumeReady)}
          onClick={() => onResume(needsCalls ? bulk.extra_calls : undefined)}>
          {needsCalls && bulk.extra_calls ? `Approve ${formatCount(bulk.extra_calls)} more requests and resume` :
            web?.active ? 'Resume web research' : searchRecheck ? 'Resume TMDB recheck' :
            refreshOnResume && remaining ? `Resume ${formatCount(remaining)} unfinished ${remaining === 1 ? 'source' : 'sources'}` : 'Resume matching'}
        </Button>}
        {(running || canResume) && <Button type="button"  disabled={!current || busy || (applying && !automaticApply)}
          onClick={operation.cancel}>{web?.active ? 'Cancel web research' : 'Cancel matching'}</Button>}
        {job.state === 'cancelled' && automaticApply && apply.state === 'interrupted' &&
          <Button type="button" disabled={!current || busy} onClick={operation.cancel}>Reconcile saved changes</Button>}
      </div>
      {canResume && bulk.catalog_resume_supported && preparationNotice}
      {current && <div role="status">{reconnectWait ? <>Waiting for ChatGPT reconnect. Reconnect the original account in <a href="/settings">AI Settings</a>.</> :
        bulk.resume_after_sync ? 'The catalog changed. Resume from the last saved result.' :
        job.message || (running && phases[phase]) || (web?.state === 'cancelled' && 'Web research cancelled. Saved results are available for review.') ||
        (web?.state === 'completed' && 'Web research complete.') || phases[job.state] || job.state}</div>}
      {automatic && (running || canResume) && phase === 'preparing' && windowEnd > 0 && <p role="status">
        {formatCount(prepared)} of {formatCount(windowEnd - windowStart)} listings prepared for ChatGPT in this batch</p>}
      {automatic && <p>Checked by CP {formatCount((bulk.previously_checked || 0) + bulk.local_checked)} · First-pass results {formatCount(bulk.first_pass_resolved)}
        {' · '}Title interpretation requests {formatCount(job.run_calls - bulk.recovery.requests)}
        {recoveryEnabled && <> · Recovery results {formatCount(bulk.recovery.completed)}
          {' · '}Recovery requests {formatCount(bulk.recovery.requests)} ({formatCount(bulk.recovery.admitted)} sent)</>}</p>}
      <small>Last saved checkpoint {bulk.checkpoint_at ? new Date(bulk.checkpoint_at * 1000).toLocaleTimeString() : 'unavailable'}</small>
      {needsCalls && !bulk.extra_calls && <p>The session has reached its request limit. Saved results are available for review.</p>}
      {automatic && bulk.automatic_counts && <p role="status">Automatic Apply · {applySummary(bulk.automatic_counts)}</p>}
      {bulk.automatic_classification && <p role="status">Category changes · {bulk.classification_counts ?
        applySummary(bulk.classification_counts) : '0 applied'}</p>}
      {apply && (!automaticApply || applying || apply.reason) && <div className="iptv-bulk-actions" aria-label="Apply progress">
        <span role="status">{apply.state === 'running' ? (apply.classification ? 'Saving categories' : 'Applying verified matches') :
          apply.state === 'stopping' ? 'Stopping Apply' : apply.state === 'interrupted' ? 'Apply interrupted' :
          apply.state === 'completed' ? 'Apply complete' : 'Apply stopped'} · {applySummary(apply.counts)} · {formatCount(apply.total)} {apply.classification ? 'category changes' : automaticApply ? 'verified' : 'confirmed'}
          {apply.reason ? ` · ${apply.reason}` : ''}</span>
        {!automaticApply && apply.state === 'interrupted' && <Button variant="primary" type="button"  disabled={!current || busy}
          onClick={() => controlApply('resume')}>Resume Apply</Button>}
        {!automaticApply && ['running', 'interrupted'].includes(apply.state) && <Button type="button" 
          disabled={!current || busy} onClick={() => controlApply('stop')}>Stop Apply</Button>}
      </div>}
      {explicitReport && <p role="status">{applySummary(explicitReport)}</p>}
      {counts && <div className="iptv-bulk-actions">
        <strong>{formatCount(pending)} {automatic ? 'verified pending' : 'awaiting Apply'} · {formatCount(counts.applied)} applied</strong>
        {!automatic && pending > 0 && <Button variant="primary" type="button"  disabled={actionsDisabled}
          onClick={() => confirmApply('verified_pending', pending)}>Apply all {formatCount(pending)} verified matches</Button>}
        {retryable > 0 && <Button type="button"  disabled={actionsDisabled}
          onClick={() => confirmApply('retry_failed', retryable)}>Retry {formatCount(retryable)} failed {retryable === 1 ? 'write' : 'writes'}</Button>}
        {webRetryable > 0 && <Button type="button" disabled={actionsDisabled}
          onClick={() => confirmApply('retry_web_failed', webRetryable)}>Retry saving {formatCount(webRetryable)} researched {webRetryable === 1 ? 'match' : 'matches'}</Button>}
        <Button type="button"  aria-expanded={showResults} onClick={() => setShowResults(value => !value)}>
          {showResults ? 'Hide proposal review' : 'Review proposals (optional)'}
        </Button>
      </div>}
      {showResults && counts && <>
        <SectionTabs as="nav" variant="inline" aria-label="Matching proposal views">{views.map(([id, label]) =>
          <SectionTab type="button" key={id} active={reviewView === id} aria-pressed={reviewView === id}
            onClick={() => chooseView(id)}>{label} ({formatCount(counts[id])})</SectionTab>)}</SectionTabs>
        {attention && <div className="iptv-review-filters">
          <Select aria-label="Filter matching results by reason" value={reviewReason} onChange={event => {
            operation.setReviewReason(event.target.value);
            operation.setPage(1);
          }}>
            <option value="">All reasons</option><option value="unmatched">Without a candidate</option>
            <option value="review">Unresolved by this scan</option><option value="issue">Scan or save issue</option>
          </Select>
        </div>}
        {!reviewReady && <p role="status">Loading proposal page…</p>}
        {reviewReady && !job.results.length && <p>{attention && reviewReason ? 'No results for this reason.' :
          reviewView === 'classifications' && bulk.automatic_classification ? 'No category changes.' :
          views.find(([id]) => id === reviewView)?.[2] || 'No listings with this scan outcome.'}</p>}
        {reviewReady && job.results.length > 0 && (['classifications', 'outcome_categorized'].includes(reviewView) ?
          <ClassificationPreviewPanel preview={review} eligible={canApplyClassification} busy={actionsDisabled}
            readOnly={bulk.automatic_classification || reviewView === 'outcome_categorized'} onApply={ids => applySelected('classification', ids)} onManualMatch={onManualPlay} /> :
          <MatchProposalPanel key={`${job.id}:${job.page}:${reviewView}:${reviewReason}`} job={{ job_id: job.id, method: 'chatgpt-bulk',
            state: actionsDisabled ? 'running' : 'ready', proposals: job.results }}
            readOnly={automatic || reviewView !== 'pending_matches'} title={views.find(([id]) => id === reviewView)?.[1] ||
              outcomeLabels[reviewView.replace('outcome_', '')]}
            busy={actionsDisabled} onApply={ids => applySelected('match', ids)} onManualMatch={onManualPlay}
            confirmedChoices={confirmedChoices} onConfirmWebCandidate={resumeReady ? confirmWebCandidate : undefined} />)}
        {reviewReady && <Pagination page={job.page} totalPages={viewPages} onPageChange={operation.setPage}
          ariaLabel="Matching proposal pagination" previousAriaLabel="Previous matching proposal page" nextAriaLabel="Next matching proposal page" />}
      </>}
    </section>}
    {confirmation && <ConfirmDialog title={retryingWrites ? 'Retry failed writes' : 'Apply verified IPTV matches'}
      body={retryingWrites ?
        `Retry ${formatCount(confirmation.count)} failed writes for ${providerName}.` :
        `Apply all ${formatCount(confirmation.count)} verified Film matches to ${providerName}. This includes every eligible proposal in the saved job, across all pages.`}
      confirmLabel={retryingWrites ? 'Retry failed writes' : 'Apply all verified matches'}
      onCancel={() => setConfirmation(null)} onConfirm={applyConfirmed} />}
  </>;
}
