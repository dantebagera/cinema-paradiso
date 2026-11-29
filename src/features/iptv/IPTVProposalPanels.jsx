import Button, { ActionLink } from '../../components/ui/Button.jsx';
import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { formatCount } from '../../utils/appUtils.js';

const matchOutcomeLabels = { 'no-candidates': 'No TMDB candidates', 'candidate-rejected': 'Candidate rejected',
  skipped: 'Skipped', 'no-match': 'No verified match', locked: 'Manual lock', review: 'Review', recommended: 'Recommended' };
const bulkOutcomeLabels = { unmatched: 'Without a candidate', review: 'Unresolved by this scan', failed: 'Scan issue',
  verified: 'Verified', categorized: 'Category suggestion' };

const canApplyClassification = item => !item.locked && item.category !== 'unclassified';
const classificationSaved = item => item.classification_apply_state === 'applied' ||
  (item.outcome === 'categorized' && item.apply_state === 'applied');
const savedPlay = item => item.category === 'plays' && !item.match_manual_lock &&
  (item.previous_category === 'plays' || item.apply_state === 'applied' || classificationSaved(item));

export function ClassificationPreviewPanel({ preview, busy, onApply, onCancel,
  eligible = canApplyClassification, onManualMatch, readOnly = false }) {
  const [selected, setSelected] = useState(() => new Set());
  useEffect(() => setSelected(new Set(readOnly ? [] :
    (preview.proposals || []).filter(eligible).map(item => item.proposal_id))), [preview, eligible, readOnly]);
  const toggle = (id) => setSelected(current => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  return <section className="iptv-proposal-panel">
    <header>
      <div><p className="screen-kicker">{readOnly ? 'Category changes' : 'Classification preview'}</p><h3>{formatCount(preview.proposals?.length || 0)} provider sources</h3></div>
      {onCancel && <Button type="button" onClick={onCancel} aria-label="Close classification preview"><X size={18} /></Button>}
    </header>
    <div className="iptv-classification-proposals">{(preview.proposals || []).map(item => {
      const Row = readOnly ? 'article' : 'label';
      const control = <Row key={item.proposal_id} className={item.locked ? 'is-locked' : ''}>
        {!readOnly && <input type="checkbox" checked={selected.has(item.proposal_id)}
          disabled={!eligible(item)} onChange={() => toggle(item.proposal_id)} />}
        <span><strong dir="auto">{item.provider_title || item.source_key}</strong>
          <small>{item.classification_previous_category || item.previous_category || 'Unknown category'} → {item.category}
            {item.method && ` · ${item.method}`}{item.confidence != null && ` · ${(Number(item.confidence) * 100).toFixed(0)}%`}</small>
          {item.review_reason && <em>{item.review_reason}</em>}
          {item.apply_state === 'applied' && <em>Applied</em>}
          {readOnly && <em>{classificationSaved(item) ? 'Category saved' :
            item.catalog_stale || [item.classification_apply_state, item.apply_state].includes('stale') ?
              'Stale category suggestion' : 'Category suggested'}</em>}
          {item.classification_apply_reason && <em>{item.classification_apply_reason}</em>}
        </span>
      </Row>;
      if (!onManualMatch || !savedPlay(item)) return control;
      return <div className="iptv-bulk-play-review" key={item.proposal_id}>{control}
        <Button type="button"  onClick={() => onManualMatch({
          category: 'plays', movie_key: `source:${item.source_key}`,
          provider_title: item.provider_title, provider_year: item.provider_year,
        })}>Manual TMDB search</Button>
      </div>;
    })}</div>
    {!readOnly && <footer><span>Preview changes no current classification.</span>
      <Button variant="primary" type="button"  disabled={busy || !selected.size} onClick={() => onApply([...selected])}>
        Apply {formatCount(selected.size)} selected classifications
      </Button>
    </footer>}
  </section>;
}

function ResearchSources({ sources }) {
  return sources.map(source => {
    let url;
    try { url = new URL(source.url); } catch { return null; }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    return <ActionLink key={source.url} size="compact" href={url.href} target="_blank" rel="noopener noreferrer">
      {source.title || url.hostname}</ActionLink>;
  });
}

function ResearchEvidence({ research }) {
  const sources = research.sources || [];
  const cited = new Set((research.candidates || []).flatMap(item => item.urls || []));
  return <div aria-label="Web research evidence">
    <strong>Web research · {research.kind || 'Unknown'}</strong>
    <p dir="auto">{research.reason}</p>
    {(research.candidates || []).map(candidate => <div key={candidate.tmdb_id}>
      <p dir="auto">{candidate.title} · TMDB {candidate.tmdb_id} · {candidate.fact}</p>
      <ResearchSources sources={sources.filter(source => candidate.urls?.includes(source.url))} />
    </div>)}
    <ResearchSources sources={sources.filter(source => !cited.has(source.url))} />
  </div>;
}

export function MatchProposalPanel({ job, busy, onApply, onCancel, onClose, onManualMatch, onConfirmWebCandidate,
  confirmedChoices = {}, selectAllInitially = false, readOnly = false, title }) {
  const [selected, setSelected] = useState(() => new Set());
  useEffect(() => setSelected(new Set(selectAllInitially ? (job.proposals || []).filter(item => Number(item.candidate_tmdb_id || 0) > 0 && !item.match_manual_lock && item.category === 'film').map(item => item.proposal_id) : [])), [job.job_id, selectAllInitially]);
  const toggle = (id) => setSelected((current) => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const canSelect = item => Number(item.candidate_tmdb_id || 0) > 0 && !item.match_manual_lock && item.apply_state !== 'applied';
  const ready = job.state === 'ready';
  const applicable = (job.proposals || []).filter(item => selected.has(item.proposal_id) && canSelect(item));
  return <section className="iptv-proposal-panel"><header><div><p className="screen-kicker">{job.method === 'chatgpt-bulk' ? 'ChatGPT bulk' : job.method === 'ai' ? 'AI-assisted' : 'TMDB'} provider-local proposal job</p><h3>{title || (job.method === 'chatgpt-bulk' ? `${formatCount(job.proposals?.length || 0)} listings on this page` : `${formatCount(job.processed || job.proposals?.length || 0)} of ${formatCount(job.total || job.proposals?.length || 0)} reviewed · ${job.state}`)}</h3></div>{onClose && <Button type="button" onClick={onClose} aria-label="Close proposal review"><X size={18} /></Button>}</header>{job.error ? <div className="iptv-error"><span>{job.error}</span></div> : null}<div className="iptv-match-proposals">{(job.proposals || []).map((proposal) => {
    const proposedId = Number(proposal.candidate_tmdb_id);
    const candidates = proposedId > 0 ? [proposal.scan_candidates?.find(item => item.tmdb_id === proposedId) ||
      { ...proposal.evidence?.candidate, tmdb_id: proposedId }] : proposal.scan_candidates || [];
    const selectable = ready && canSelect(proposal);
    const categorySaved = classificationSaved(proposal);
    const category = proposal.apply_state === 'applied' || categorySaved ? proposal.category : proposal.previous_category || proposal.category;
    const outcomeLabel = bulkOutcomeLabels[proposal.outcome] || proposal.outcome;
    const headline = proposal.apply_state === 'applied' ? 'Applied' : proposal.apply_state || outcomeLabel;
    const research = proposal.evidence?.web_research;
    const confirmedId = confirmedChoices[proposal.source_key] || proposal.web_confirmed_tmdb_id;
    const researchFacts = new Map((research ? proposal.evidence.candidates || [] : []).map(item => [item.tmdb_id, item]));
    return <article key={proposal.proposal_id} className={`is-${proposal.recommendation || 'review'}`}>
      {readOnly ? <strong>{headline}</strong> :
        <label><input type="checkbox" checked={selected.has(proposal.proposal_id)} disabled={!selectable || busy}
          onChange={() => toggle(proposal.proposal_id)} /><span>{matchOutcomeLabels[proposal.recommendation] || 'Review'}</span></label>}
      <div className="iptv-proposal-comparison">
        <div><small>Provider source</small><strong dir="auto">{proposal.provider_title}</strong>
          <span>{proposal.provider_year || 'Year unknown'} · {proposal.category || 'unclassified'}</span></div>
        <div><small>{proposedId > 0 ? 'Proposed TMDB identity' : 'Saved TMDB candidates'}</small>
          {candidates.length ? candidates.map(candidate => <div key={candidate.tmdb_id} className={research ? 'iptv-researched-candidate' : undefined}>
            <strong dir="auto">{candidate.title || `TMDB ${candidate.tmdb_id}`}</strong>
            <span>{candidate.year || 'Year unknown'} · TMDB {candidate.tmdb_id}</span>
            {researchFacts.get(candidate.tmdb_id)?.directors?.length > 0 &&
              <span dir="auto">Director · {researchFacts.get(candidate.tmdb_id).directors.join(', ')}</span>}
            {researchFacts.get(candidate.tmdb_id)?.runtime_minutes > 0 &&
              <span>{researchFacts.get(candidate.tmdb_id).runtime_minutes} min</span>}
            {research?.kind === 'film' && proposal.research_fingerprints?.[candidate.tmdb_id] &&
              <ActionLink size="compact" href={`https://www.themoviedb.org/movie/${candidate.tmdb_id}`}
                target="_blank" rel="noopener noreferrer">View TMDB {candidate.tmdb_id}</ActionLink>}
            {candidate.reason && <em>{candidate.reason}</em>}
            {onConfirmWebCandidate && research?.kind === 'film' && proposal.outcome === 'review' &&
              !confirmedId && !proposal.match_manual_lock && proposal.research_fingerprints?.[candidate.tmdb_id] &&
              <Button type="button" disabled={busy}
                aria-label={`Choose ${candidate.title || 'movie'}${candidate.year ? ` (${candidate.year})` : ''}, TMDB ${candidate.tmdb_id}`}
                onClick={() => onConfirmWebCandidate(proposal.source_key, candidate.tmdb_id)}>
                Choose {candidate.title || `TMDB ${candidate.tmdb_id}`}{candidate.year ? ` (${candidate.year})` : ''}
              </Button>}</div>) : <strong>No candidate recorded</strong>}</div>
      </div>
      {research && <ResearchEvidence research={research} />}
      {confirmedId && <strong role="status">Manual choice saved · TMDB {confirmedId}</strong>}
      {proposedId > 0 && proposal.confidence != null && <p>Confidence {Number(proposal.confidence).toFixed(1)}
        {proposal.evidence?.runner_up_gap != null && ` · runner-up gap ${Number(proposal.evidence.runner_up_gap).toFixed(1)}`}</p>}
      {proposal.evidence?.search_hints?.length > 0 && <p dir="auto">ChatGPT search hints: {proposal.evidence.search_hints.join(', ')}</p>}
      {proposal.evidence?.recovery && <small>{proposal.evidence.recovery.attempts ? 'Candidate recovery' : 'Recovery evidence check'}</small>}
      {(proposal.warnings || []).filter(warning => warning !== proposal.review_reason).map(warning => <em key={warning}>{warning}</em>)}
      {onManualMatch && (job.method === 'chatgpt-bulk' ? savedPlay(proposal) : !readOnly || proposal.apply_state !== 'applied' || proposal.category === 'plays') &&
        !['sports', 'music'].includes(proposal.category) && <Button type="button" disabled={busy} onClick={() => onManualMatch({
          category, movie_key: `source:${proposal.source_key}`, provider_title: proposal.provider_title,
          provider_year: proposal.provider_year, name: proposal.provider_title,
        })}>Manual search</Button>}
      {categorySaved && <em>Category saved</em>}
      {proposal.classification_apply_reason && <em>{proposal.classification_apply_reason}</em>}
      {proposal.review_reason && <em>{proposal.review_reason}</em>}
      {proposal.apply_reason && <em>{proposal.apply_reason}</em>}
      {!readOnly && proposal.apply_state && proposal.apply_state !== 'pending' &&
        <strong className={`is-${proposal.apply_state}`}>{proposal.apply_state}: {proposal.apply_result}</strong>}
    </article>;
  })}</div>{!readOnly && <footer><Button type="button"  disabled={!ready || busy} onClick={() => setSelected(new Set((job.proposals || []).filter((item) => item.recommendation === 'recommended' && canSelect(item)).map((item) => item.proposal_id)))}>Select recommended</Button>{ready && onCancel ? <Button type="button"  disabled={busy} onClick={onCancel}>Cancel job</Button> : null}<Button variant="primary" type="button"  disabled={!ready || busy || !applicable.length} onClick={() => onApply(applicable.map(item => item.proposal_id))}>Apply {formatCount(applicable.length)} selected proposals</Button></footer>}</section>;
}
