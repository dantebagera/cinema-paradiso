import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Film, Loader2, Search, WandSparkles, X } from 'lucide-react';
import { iptvApi } from '../../api/iptv.js';
import Button from '../../components/ui/Button.jsx';
import DialogShell, { DialogHeader } from '../../components/ui/DialogShell.jsx';
import { Input, Select } from '../../components/ui/FormField.jsx';
import { ClassificationPreviewPanel } from './IPTVProposalPanels.jsx';
import { iptvMovieIdentity, IPTV_MOVIE_CATEGORIES } from './iptvMovieFilters.js';

const actionLabels = { category: 'Choose category', compare: 'Compare matches', search: 'Search for match' };
const processingLabels = { waiting: 'Waiting for first pass', paused: 'Matching paused', running: 'Matching in progress' };
const categoryName = id => IPTV_MOVIE_CATEGORIES.find(([key]) => key === id)?.[1] || id;
const sourceIdentity = movie => iptvMovieIdentity(movie.provider_title || movie.name, movie.provider_year || movie.year);

export default function MatchMetadataModal({ providerId, movie, initialMode, onSaved, onRefresh, onClose }) {
  const [listing, setListing] = useState(movie);
  const [mode, setMode] = useState(initialMode);
  const [query, setQuery] = useState(() => sourceIdentity(movie).title);
  const [year, setYear] = useState(() => sourceIdentity(movie).year);
  const [category, setCategory] = useState('');
  const [preview, setPreview] = useState(null);
  const [receipt, setReceipt] = useState(null);
  const [search, setSearch] = useState(null);
  const [comparison, setComparison] = useState(null);
  const [comparisonAttempt, setComparisonAttempt] = useState(0);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState(null);
  const currentRequest = useRef(null);
  const mounted = useRef(false);
  const movieKey = movie.movie_key;
  const comparing = mode === 'compare';
  const review = Boolean(movie.review_action);

  // The workspace unmounts this dialog when the provider, account or listing changes.
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; currentRequest.current = null; };
  }, []);

  useEffect(() => {
    if (!comparing) return undefined;
    const controller = new AbortController();
    setComparison(null);
    setError(null);
    iptvApi.movieMatchComparison(providerId, movieKey, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted || !mounted.current) return;
      if (result.review_item) setListing({ ...result.review_item, movie_key: movieKey });
      setComparison(result);
    }).catch(failure => { if (!controller.signal.aborted && mounted.current) setError(failure); });
    return () => controller.abort();
  }, [comparing, comparisonAttempt, movieKey, providerId]);

  async function request(kind, perform, receive) {
    if (currentRequest.current) return;
    const operation = {};
    currentRequest.current = operation;
    setBusy(kind);
    setError(null);
    try {
      const result = await perform();
      if (mounted.current && currentRequest.current === operation) receive(result);
    } catch (failure) {
      if (mounted.current && currentRequest.current === operation) setError(failure);
    } finally {
      if (mounted.current && currentRequest.current === operation) {
        currentRequest.current = null;
        setBusy('');
      }
    }
  }

  function startAction(nextMode) {
    const identity = sourceIdentity(listing);
    setQuery(identity.title);
    setYear(identity.year);
    setSearch(null);
    setError(null);
    setPreview(null);
    setReceipt(null);
    setComparison(null);
    setMode(nextMode);
  }

  function searchTMDB() {
    const identity = sourceIdentity(listing);
    const title = query.trim();
    const exact = listing.category === 'plays' && /^tmdb:(\d+)$/i.exec(title);
    setSearch(null);
    return request('search', () => iptvApi.movieMatchSearch(providerId, movieKey, {
      q: exact || title === identity.title ? '' : title,
      year: year.trim() === identity.year ? '' : year.trim(),
      ...(exact ? { tmdb_id: exact[1] } : {}),
      ...(movie.review_play ? { review_play: '1', review_account_id: movie.review_account_id } : {}),
    }), setSearch);
  }

  function applyMatch(candidate) {
    const revision = movie.review_play ? search?.review_revision : listing.review_revision;
    if (movie.review_play && !revision) return;
    const checked = comparing ? { tmdb_id: candidate.tmdb_id, title: candidate.title, year: candidate.year } : undefined;
    const generation = comparing ? comparison.catalog_generation : search.catalog_generation;
    return request('save', () => iptvApi.setMovieMatch(providerId, movieKey, candidate.tmdb_id,
      listing.category, generation, revision, checked), () => onSaved(true));
  }

  function previewCategory() {
    return request('preview', () => iptvApi.movieClassificationPreview(providerId, {
      selection_mode: 'explicit', selected_keys: [listing.source_key], category, review_revision: listing.review_revision,
    }), setPreview);
  }

  function applyCategory(ids) {
    return request('save', () => iptvApi.movieClassificationApply(providerId, {
      catalog_generation: preview.catalog_generation, review_revision: preview.review_revision || listing.review_revision,
      proposals: preview.proposals.filter(item => ids.includes(item.proposal_id)).map(item => ({ ...item, selected: true })),
    }), result => {
      if (!result.applied?.includes(listing.source_key)) throw new Error('The category could not be saved. Refresh this listing and try again.');
      if (result.review_item) setListing({ ...result.review_item, movie_key: movieKey });
      setPreview(null);
      setReceipt(result);
      onSaved(false);
    });
  }

  const title = receipt ? 'Category saved' : review ? actionLabels[mode] : 'Match metadata';
  const providerTitle = listing.provider_title || listing.name || '';
  const showProviderYear = review && listing.provider_year && !providerTitle.includes(String(listing.provider_year));
  const dismiss = () => { if (busy !== 'save') onClose(); };
  const refresh = () => { onClose(); onRefresh(); };
  const changed = error?.status === 409;
  const candidates = (comparing ? comparison : search)?.items || [];
  const nextAction = receipt?.processing_status ? 'search' : receipt?.review_item?.review_action;
  return <div className="iptv-modal-backdrop" role="presentation" onClick={dismiss}>
    <DialogShell size="wide" className="iptv-match-dialog" role="dialog" aria-modal="true"
      aria-label={review ? title : 'Match IPTV movie metadata'} onClick={event => event.stopPropagation()}>
      <DialogHeader as="header"><div><p className="screen-kicker">Provider-local metadata</p><h2>{title}</h2>
        <span dir="auto">{providerTitle}{showProviderYear ? ' · ' + listing.provider_year : ''}</span>
      </div><Button type="button" disabled={busy === 'save'} onClick={dismiss} aria-label="Close metadata matching"><X size={18} /></Button></DialogHeader>
      {!receipt && !comparing && listing.review_reason_text && <p className="iptv-match-warning">{listing.review_reason_text}</p>}
      {error && <div className="iptv-error" role="alert"><span>{error.message}</span>
        {review && <Button type="button" onClick={refresh}>Refresh listing</Button>}
        {comparing && !comparison && !changed && <Button type="button" onClick={() => setComparisonAttempt(value => value + 1)}>Retry comparison</Button>}
      </div>}
      {receipt ? <>
        <p>{categoryName(receipt.category || category)} saved</p>
        {processingLabels[receipt.processing_status] && <p role="status">{processingLabels[receipt.processing_status]}</p>}
        {!receipt.processing_status && receipt.review_item?.review_reason_text && <p>{receipt.review_item.review_reason_text}</p>}
        {receipt.review_item && nextAction && <Button type="button" onClick={() => startAction(nextAction)}>{actionLabels[nextAction]}</Button>}
      </> : mode === 'category' ? <>
        {listing.suggested_category && <p>Suggested category: {categoryName(listing.suggested_category)}</p>}
        <div className="iptv-match-search">
          <label><span>Category</span><Select value={category} disabled={Boolean(busy)} onChange={event => { setCategory(event.target.value); setPreview(null); }}>
            <option value="">Choose a category</option>
            {IPTV_MOVIE_CATEGORIES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </Select></label>
          <Button type="button" disabled={!category || Boolean(busy) || changed} onClick={previewCategory}>Preview category</Button>
        </div>
        {preview && <ClassificationPreviewPanel preview={preview} busy={Boolean(busy) || changed} onApply={applyCategory} />}
      </> : <>
        {comparing ? <>
          {!comparison && !error && <p role="status">Checking the current provider listing and TMDB matches…</p>}
          {comparison && <Button type="button" disabled={Boolean(busy)} onClick={() => startAction('search')}>Search again</Button>}
        </> : <>
          <div className="iptv-match-search">
            <label><span>Title</span><Input value={query} disabled={Boolean(busy)} onChange={event => { setQuery(event.target.value); setSearch(null); }} dir="auto" /></label>
            <label><span>Year</span><Input type="number" value={year} disabled={Boolean(busy)} onChange={event => { setYear(event.target.value); setSearch(null); }} /></label>
            <Button variant="primary" type="button" disabled={Boolean(busy) || !query.trim() || changed} onClick={searchTMDB}>
              {busy === 'search' ? <Loader2 className="spin" size={15} /> : <Search size={15} />} Search TMDB
            </Button>
          </div>
          <p className="iptv-match-warning">{listing.category === 'plays'
            ? 'This source stays in Plays. To look up a known record, enter its ID as tmdb:781869 in the title field.'
            : 'A selection is locked to this provider until you correct or remove it.'}</p>
        </>}
        <div className="iptv-match-results">
          {candidates.map(candidate => <article key={candidate.tmdb_id} className={`is-${candidate.result_class || 'plausible'}`}>
            <div className="iptv-match-poster">{candidate.poster_url ? <img src={candidate.poster_url} alt="" /> : <Film size={24} />}</div>
            <div><strong dir="auto">{candidate.title}</strong><span>{candidate.year || 'Year unknown'} · TMDB {candidate.tmdb_id}</span>
              {candidate.provenance === 'earlier-scan' && <small>From an earlier scan</small>}
              {candidate.provenance === 'scan' && <small>From the saved scan</small>}
              {comparing ? candidate.reason && <p>{candidate.reason}</p> : <p dir="auto">{candidate.plot || 'No plot supplied by TMDB.'}</p>}
            </div>
            <Button type="button" disabled={Boolean(busy) || changed || (movie.review_play && !search?.review_revision)} onClick={() => applyMatch(candidate)}>
              {candidate.result_class === 'low-relevance' ? 'Review and use' : 'Use this match'}
            </Button>
          </article>)}
          {!busy && !error && !candidates.length && (!comparing || comparison) &&
            <div className="iptv-match-empty"><WandSparkles size={22} /><span>{comparing ? 'No current TMDB candidate could be confirmed.'
              : search ? 'No matches found.' : 'Search for the correct TMDB movie. Nothing is matched automatically from this dialog.'}</span></div>}
        </div>
      </>}
    </DialogShell>
  </div>;
}
