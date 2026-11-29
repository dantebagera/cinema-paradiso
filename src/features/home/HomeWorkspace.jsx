import Button from '../../components/ui/Button.jsx';
import SectionTabs, { SectionTab } from '../../components/ui/SectionTabs.jsx';
import WorkspaceEmptyState from '../../components/WorkspaceEmptyState.jsx';
import {
  AlertTriangle, ArrowRight, Bell, Download, HardDrive, Link as LinkIcon, Loader2,
  RefreshCw, ScanSearch, Sparkles, Trash2, X
} from 'lucide-react';
import { memo, useCallback, useEffect, useId, useRef, useState } from 'react';
import homeHeaderArtUrl from '../../assets/home-film-projector.png';
import HorizontalCardRail from '../../components/HorizontalCardRail.jsx';
import HomeTrailersPanel from './HomeTrailersPanel.jsx';
import SourceReviewDialog from '../../components/SourceReviewDialog.jsx';
import ListEditorModal from '../../components/ListEditorModal.jsx';
import Tooltip from '../../components/Tooltip.jsx';
import SearchModeSelect from '../search/SearchModeSelect.jsx';
import useDismissiblePopover from '../../hooks/useDismissiblePopover.js';
import useMovieCollectionCache from '../../hooks/useMovieCollectionCache.js';
import { CATALOG_GENERATION_CHANGED_EVENT } from '../../api/library.js';
import { previewSourceReview } from '../../api/sourceReview.js';
import { announceCurationChanged, fetchCurationJson } from '../../api/curation.js';
import './home.css';
import { movieDisplayTitle } from '../../utils/movieLanguage.js';
import { DiscoverMovieCard } from '../../components/SharedMovieCards.jsx';
import { ContinueMovieCard, UpcomingMovieCard } from '../../components/movie-card/MovieCard.jsx';
import { cx, formatCount, movieKey, sortFollowedReleases } from '../../utils/appUtils.js';
import { canonicalOwnedMovie, discoverMoviePayload, listsForDiscoverMovie, ownedMovieFor } from '../../discoverUtils.js';
import { formatReleaseDateLabel, isUnreleasedMovie } from '../../utils/moviePresentation.js';

export default memo(function HomeWorkspace(props) {
  const { stats, statsError, statsUpdatedAt, loading, movies, moviesFallback, upcomingMovies, upcomingError,
    homeTrailers, homeTrailersError, ownership, followed, followedChecking, onScanFollowed,
    selectedMovie, selectedOwnership, selectedDetails, onSelectSection, onOpenDiscoverList, onOpenCleanup,
    onSelectMovie, onOpenHomeTrailer, onRetryHomeTrailers, onLoadMoreHomeTrailers, onRetryStats, onRetryHomeMovies,
    onPlay, onStream, streamingAvailable, streamingLabel, onFindTorrent, onTrailer, onFollow, userLists,
    onToggleSystemList, onEditPoster, onOpenFileDetails, continueWatching = [], onResumeWatching,
    continueTab, onContinueTabChange, continueLoading, continueErrors, continueHasItems, onRetryContinueWatching, onChooseWatchingSource,
    onRestartWatching, onRemoveWatching, onViewWatchingCard, onOpenDiscoverPerson, onOpenDiscoverCollection, onOpenUserList, notify } = props;
  const [listEditorTarget, setListEditorTarget] = useState(null);
  const [sourceReview, setSourceReview] = useState(null);
  const sourceRequest = useRef(0);
  const downloadTrigger = useRef(null);
  const [detailSection, setDetailSection] = useState('trending');
  const gridRef = useRef(null);
  const detailRef = useRef(null);
  const origin = useRef(null);
  const restoreGeneration = useRef(0);
  const selectedKey = selectedMovie ? movieKey(selectedMovie) : '';
  const selectedFollowedMovie = followed.find(item => movieKey(item) === selectedKey) || null;
  const { getView: getCollectionView, load: loadCollection, clear: clearCollections } = useMovieCollectionCache();
  const collectionView = getCollectionView(selectedDetails);
  useEffect(() => {
    if (selectedMovie && collectionView.status === 'idle') loadCollection(selectedDetails);
  }, [selectedMovie, selectedDetails, collectionView.status, loadCollection]);
  useEffect(() => {
    window.addEventListener(CATALOG_GENERATION_CHANGED_EVENT, clearCollections);
    return () => window.removeEventListener(CATALOG_GENERATION_CHANGED_EVENT, clearCollections);
  }, [clearCollections]);
  const closeSourceReview = useCallback(() => {
    const request = ++sourceRequest.current;
    setSourceReview(null);
    // The loading trigger is disabled until React commits the closed state.
    window.requestAnimationFrame(() => {
      if (request === sourceRequest.current && downloadTrigger.current?.getClientRects().length && !downloadTrigger.current.disabled) {
        downloadTrigger.current.focus({ preventScroll: true });
      }
    });
  }, []);
  useDismissiblePopover(Boolean(sourceReview), closeSourceReview, downloadTrigger, gridRef, undefined,
    { dismissOutside: false, workspaceOnly: true });
  useEffect(() => () => { sourceRequest.current += 1; }, []);
  async function downloadAvailable(movies) {
    if (!movies.length) return;
    const request = ++sourceRequest.current;
    setSourceReview({ loading: true, rows: [], error: '', title: 'Download available followed movies' });
    try {
      const data = await previewSourceReview(movies.map(movie => ({
        tmdb_id: movie.tmdb_id || '', imdb_id: movie.imdb_id || '',
        title: movie.title, year: movie.year, poster_url: movie.poster_url
      })));
      if (request !== sourceRequest.current) return;
      setSourceReview({ loading: false, rows: data.rows || [], blocked: data.blocked || [],
        defaults: data.defaults || {}, error: '', title: 'Download available followed movies' });
    } catch (error) {
      if (request === sourceRequest.current) setSourceReview(current => ({ ...current, loading: false, error: error.message }));
    }
  }
  function selectMovie(movie, section) {
    if (movieKey(movie) === selectedKey && section === detailSection) { closeDetails(); return; }
    const workspace = gridRef.current?.closest('.workspace');
    restoreGeneration.current += 1;
    origin.current = { workspace, top: workspace?.scrollTop || 0, element: document.activeElement };
    setDetailSection(section);
    onSelectMovie(movie);
  }
  function closeDetails() {
    const generation = ++restoreGeneration.current;
    onSelectMovie(null);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const saved = origin.current;
      if (generation !== restoreGeneration.current || !saved || !gridRef.current || gridRef.current.closest('.workspace-panel')?.hidden) return;
      saved.workspace?.scrollTo({ top: saved.top, behavior: 'instant' });
      saved.element?.focus({ preventScroll: true });
      origin.current = null;
    }));
  }
  async function updateList(url, method, payload) {
    const result = await fetchCurationJson(url, {
      method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    announceCurationChanged();
    return result;
  }
  async function removeFromList(listId, movie) {
    try {
      await updateList(`/api/user/lists/${encodeURIComponent(listId)}/movies`, 'DELETE', { movie });
    } catch (error) {
      notify(error.message, 'error');
    }
  }
  useEffect(() => {
    if (!selectedKey || gridRef.current?.closest('.workspace-panel')?.hidden) return;
    const frame = requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: 'nearest', behavior: 'instant' }));
    return () => cancelAnimationFrame(frame);
  }, [selectedKey, detailSection]);
  function detailsFor(section) {
    if (!selectedMovie || detailSection !== section) return null;
    const itemLists = listsForDiscoverMovie(selectedMovie, userLists, selectedOwnership);
    const payload = discoverMoviePayload(selectedMovie, selectedOwnership);
    return <div className="home-inline-details" ref={detailRef}>
      <div className="home-details-heading"><span>Movie details</span><Button type="button" size="compact" onClick={closeDetails} aria-label="Close movie details"><X size={17} />Close</Button></div>
      <DiscoverMovieCard key={selectedKey} movie={selectedMovie} owned={selectedOwnership}
        details={selectedDetails || { loading: true }} expanded showRelatedMovies={false}
        followed={Boolean(selectedFollowedMovie)} releaseAvailable={selectedFollowedMovie?.status === 'available'} streamOwned
        itemLists={itemLists}
        collection={collectionView.data} collectionStatus={collectionView.status} collectionError={collectionView.error}
        onCollectionRetry={() => loadCollection(selectedDetails, { force: true })}
        onEditLists={() => setListEditorTarget(payload)}
        onRemoveFromList={listId => removeFromList(listId, payload)}
        onListBrowse={list => onOpenUserList(selectedMovie, list)}
        onPersonBrowse={(role, person) => onOpenDiscoverPerson(selectedMovie, role, person)}
        onPersonDiscover={(role, person) => onOpenDiscoverPerson(selectedMovie, role, person, { fullFilmography: true })}
        onPersonAwardDiscover={(role, person, award) => onOpenDiscoverPerson(selectedMovie, role, person, { award })}
        onCollectionBrowse={collection => onOpenDiscoverCollection(selectedMovie, collection)}
        watched={itemLists.some(list => list.system_type === 'watched')}
        watchlisted={itemLists.some(list => list.system_type === 'watchlist')}
        onToggleDetails={closeDetails} onPlay={onPlay} onStream={onStream} streamingAvailable={streamingAvailable} streamingLabel={streamingLabel}
        onFindTorrent={onFindTorrent} onTrailer={movie => onTrailer(movie, selectedDetails?.trailer_url || '')} onFollow={onFollow}
        onToggleWatched={selectedOwnership ? () => onToggleSystemList('watched', selectedMovie, selectedOwnership) : undefined}
        onToggleWatchlist={() => onToggleSystemList('watchlist', selectedMovie, selectedOwnership)}
        onEditPoster={selectedOwnership ? () => onEditPoster(selectedOwnership, selectedMovie) : undefined} onOpenFileDetails={onOpenFileDetails} />
    </div>;
  }
  return <div ref={gridRef} className="home-grid">
    <section className="hero-panel" aria-labelledby="home-banner-title">
      <img className="home-hero-art" src={homeHeaderArtUrl} alt="" aria-hidden="true" />
      <div className="hero-copy">
        <div className="home-hero-title-row"><h1 id="home-banner-title">Home</h1><p className="screen-kicker">Cinematic archive console</p></div>
        <h2>Your movie archive, under command.</h2>
        <p>A richer movie library. More to discover. AI to guide you. Ready to stream.</p>
      </div>
    </section>
    <div className="home-status-grid">
    <HealthPanel stats={stats} error={statsError} updatedAt={statsUpdatedAt} loading={loading.stats} onRetry={onRetryStats} onOpenLibrary={() => onSelectSection('library')} onOpenCleanup={onOpenCleanup} />
    <section className="home-followed-section"><ReleasePanel followed={followed} checking={followedChecking} onScan={onScanFollowed} onSelectMovie={movie => selectMovie(movie, 'followed')} onDownload={downloadAvailable} downloadTrigger={downloadTrigger} preparing={Boolean(sourceReview?.loading)} /></section>
    {detailsFor('followed')}
    </div>
    <HomeTrailersPanel feed={homeTrailers} loading={loading.trailers} refreshing={loading.trailersRefreshing} loadingMore={loading.trailersMore} error={homeTrailersError} onOpenVideo={onOpenHomeTrailer} onRetry={onRetryHomeTrailers} onLoadMore={onLoadMoreHomeTrailers} />
    {(continueHasItems || continueLoading || continueErrors?.length > 0 || continueWatching.length > 0) &&
      <ContinueWatchingRail items={continueWatching} tab={continueTab} onTabChange={onContinueTabChange}
        loading={continueLoading} errors={continueErrors} onRetry={onRetryContinueWatching}
        onResume={onResumeWatching} onRestart={onRestartWatching} onRemove={onRemoveWatching}
        onViewCard={onViewWatchingCard} onChooseSource={onChooseWatchingSource} />}
    <div className="home-poster-stack">
    <section className="movie-rail home-poster-section" aria-label="Trending movies">
      <HorizontalCardRail label="Trending movies" arrowPlacement="edges" visibleCount={7} minCardWidth={176} trackClassName="home-trending-track" header={<div className="section-heading"><div><h3>{moviesFallback ? 'Movie suggestions' : 'Trending movies'}</h3><p>{moviesFallback ? 'Trending is unavailable. Showing saved suggestions.' : 'Popular this week.'}</p></div><button className="home-section-link" onClick={() => onSelectSection('discover')}>Open Discover<ArrowRight size={15} /></button></div>}>
        {loading.movies ? Array.from({ length: 7 }, (_, index) => <div className="upcoming-movie-card skeleton-card" key={index} />) : movies.map(movie => {
          const display = canonicalOwnedMovie(movie, ownedMovieFor(movie, ownership));
          return <UpcomingMovieCard key={movieKey(movie)} title={movieDisplayTitle(display)} posterUrl={display.poster_url} backdropUrl={display.backdrop_url} releaseLabel={display.year} selected={movieKey(movie) === selectedKey} onSelect={() => selectMovie(movie, 'trending')} />;
        })}
      </HorizontalCardRail>{detailsFor('trending')}
    </section>
    <ComingSoonPanel movies={upcomingMovies} loading={loading.upcoming} error={upcomingError} selectedMovie={selectedMovie} onSelectMovie={movie => selectMovie(movie, 'upcoming')} onViewAll={() => onOpenDiscoverList('upcoming')} onRetry={onRetryHomeMovies}>{detailsFor('upcoming')}</ComingSoonPanel>
    </div>
    {sourceReview && <SourceReviewDialog state={sourceReview} setState={setSourceReview} onClose={closeSourceReview} notify={notify} />}
    {listEditorTarget && <ListEditorModal item={listEditorTarget} items={[]} lists={userLists}
      onClose={() => setListEditorTarget(null)}
      onCreate={name => updateList('/api/user/lists', 'POST', { name })}
      onAdd={(listId, movie) => updateList(`/api/user/lists/${encodeURIComponent(listId)}/movies`, 'POST', { movie })} />}
  </div>;
});

function ComingSoonPanel({ movies, loading, error, selectedMovie, onSelectMovie, onViewAll, onRetry, children }) {
  return <section className="coming-soon-panel home-poster-section" aria-labelledby="coming-soon-heading">
    <HorizontalCardRail label="Upcoming movies" arrowPlacement="edges" visibleCount={7} minCardWidth={176} trackClassName="coming-soon-grid" header={<div className="section-heading"><h3 id="coming-soon-heading">Coming soon</h3><button className="home-section-link" onClick={onViewAll}>View all<ArrowRight size={15} /></button></div>}>
      {loading ? Array.from({ length: 7 }, (_, index) => <div className="upcoming-movie-card skeleton-card" key={index} />) : !error && (movies || []).map(movie => <UpcomingMovieCard key={movieKey(movie)} title={movieDisplayTitle(movie)} posterUrl={movie.poster_url} backdropUrl={movie.backdrop_url} releaseLabel={formatReleaseDateLabel(movie.release_date)} selected={movieKey(movie) === movieKey(selectedMovie || {})} onSelect={() => onSelectMovie(movie)} />)}
    </HorizontalCardRail>
    {!loading && (error || !movies?.length) && <div className="home-feed-empty"><Sparkles size={22} /><strong>{error ? 'Upcoming movies are temporarily unavailable.' : 'No upcoming movies are available.'}</strong>{error && <><span>{error}</span><button className="ghost-link" onClick={onRetry}>Retry</button></>}</div>}
    {children}
  </section>;
}

function remainingLabel(seconds) {
  const minutes = Math.max(1, Math.ceil((Number(seconds) || 0) / 60));
  if (minutes < 60) return `${minutes} min remaining`;
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder ? `${hours} hr ${remainder} min remaining` : `${hours} hr remaining`;
}

const watchingTabs = ['movies', 'shows', 'channels', 'all'];

function continuationDetails(item, title) {
  const provider = item.provider_name || (item.source.type === 'local_tv' ? 'TV Library' : 'Movie Library');
  const subject = [title, item.episode_label].filter(Boolean).join(' · ');
  if (item.available === false) {
    return { caption: [`${provider} unavailable`, item.episode_label, 'Retry'].filter(Boolean).join(' · '),
      playLabel: `Retry ${provider} for ${subject}` };
  }
  if (item.source.type === 'local_movie') return { caption: remainingLabel(item.remaining_seconds) };
  if (item.source.type === 'local_tv') {
    const { label, target, playable } = item.primary_action;
    return { caption: `${label} · ${target.code} · ${target.title}${playable ? '' : ' · Missing locally'}` };
  }
  if (item.action === 'live') {
    const watched = new Date(item.last_played_at * 1000);
    return { caption: `Watch live · ${provider} · Last watched ${watched.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })}`,
      playLabel: `Watch live · ${title} on ${provider}` };
  }
  if (item.action === 'reopen') {
    const action = `Reopen on ${provider}`;
    return { caption: [action, item.episode_label].filter(Boolean).join(' · '), playLabel: `${action} · ${subject}` };
  }
  const seconds = Math.floor(item.position_ms / 1000);
  const time = item.remaining_seconds != null ? remainingLabel(item.remaining_seconds)
    : `Resume at ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  return { caption: [provider, item.episode_label, time].filter(Boolean).join(' · '), playLabel: `Resume ${subject} on ${provider}` };
}

function ContinueWatchingRail({ items, tab = 'all', onTabChange, loading, errors = [], onRetry,
  onResume, onRestart, onRemove, onViewCard, onChooseSource }) {
  const menuGroup = useId();
  const trackId = useId();
  function moveTab(event, index) {
    const count = watchingTabs.length;
    const next = { ArrowLeft: (index + count - 1) % count, ArrowRight: (index + 1) % count, Home: 0, End: count - 1 }[event.key];
    if (next == null) return;
    event.preventDefault();
    event.currentTarget.parentElement.children[next].focus();
    onTabChange(watchingTabs[next]);
  }
  const header = <div className="section-heading">
    <div><p className="screen-kicker">Your screening room</p><h3 id="continue-watching-heading">Continue Watching</h3></div>
    <SectionTabs variant="inline" role="tablist" aria-label="Continue Watching categories">
      {watchingTabs.map((value, index) => <SectionTab key={value} type="button" role="tab" active={tab === value}
        aria-selected={tab === value} aria-controls={trackId} tabIndex={tab === value ? 0 : -1}
        onClick={() => onTabChange(value)} onKeyDown={event => moveTab(event, index)}>
        {value[0].toUpperCase() + value.slice(1)}
      </SectionTab>)}
    </SectionTabs>
  </div>;
  return <section className="continue-watching-panel" aria-labelledby="continue-watching-heading">
    <HorizontalCardRail label="Continue Watching" arrowPlacement="header" cardWidth="156px" nativeScrollbar
      trackClassName="continue-watching-viewport" trackRole="tabpanel" trackId={trackId}
      trackLabel={`Continue Watching · ${tab}`} resetKey={tab} header={header}>
      {items.map(item => {
        const title = item.source.type === 'local_movie' ? movieDisplayTitle(item) : item.title;
        const { caption, playLabel } = continuationDetails(item, title);
        const menu = item.menu_actions;
        return <ContinueMovieCard key={item.display_key} title={title} menuGroup={menuGroup}
          posterUrl={item.poster_url} backdropUrl={item.backdrop_url} artworkKind={item.media_type === 'channel' ? 'logo' : 'poster'}
          progress={item.action === 'resume' ? item.progress : null} remainingLabel={caption} playLabel={playLabel}
          onResume={() => onResume(item)} onRestart={menu.includes('restart') && (() => onRestart(item))}
          onRemove={menu.includes('remove') && (() => onRemove(item))} onViewCard={menu.includes('view_card') && (() => onViewCard(item))}
          onChooseSource={item.available === false && item.can_choose_source && onChooseSource && (() => onChooseSource(item))} />;
      })}
    </HorizontalCardRail>
    {errors.length > 0 ? <WorkspaceEmptyState size="compact" role="status" title="Some viewing history is unavailable"
      description={errors.join(' · ')} actions={<Button size="compact" type="button" onClick={onRetry}>Retry</Button>} />
      : !items.length && <WorkspaceEmptyState size="compact" role="status"
        title={loading ? 'Loading viewing history…' : `No ${tab} to continue`} />}
  </section>;
}

function HealthPanel({ stats, loading, error, updatedAt, onRetry, onOpenLibrary, onOpenCleanup }) {
  const cards = [
    { label: 'Files', value: stats?.total_files, detail: `${formatCount(stats?.unique_titles)} unique titles`, icon: HardDrive, tone: 'blue' },
    { label: 'Low quality', value: stats?.low_quality_count, detail: 'below 1080p', icon: AlertTriangle, tone: 'amber', tab: 'low' },
    { label: 'Duplicates', value: stats?.duplicate_groups, detail: `${formatCount(stats?.extra_copies)} extra copies`, icon: Trash2, tone: 'red', tab: 'duplicates' },
    { label: 'Unmatched', value: stats?.unmatched_count, detail: 'files without accepted metadata', icon: LinkIcon, tone: 'violet', tab: 'unmatched' },
    { label: 'Identity review', value: stats?.identity_review_count, detail: `${formatCount(stats?.identity_review_recommended)} recommended corrections`, icon: ScanSearch, tone: 'cyan', tab: 'identity' }
  ];
  return <section className="health-panel" aria-label="Library health">
    <div className="section-heading"><div><p className="screen-kicker">Library health</p><h3>Offline archive status</h3></div>{loading && <Loader2 className="spin" size={18} />}</div>
    {loading && !stats ? <div className="home-health-state" role="status"><Loader2 className="spin" size={22} /><span>Loading library status…</span></div> : !stats ? <div className="home-health-state" role="status"><AlertTriangle size={22} /><div><strong>Library status is unavailable</strong><p>{error || 'Counts could not be refreshed.'}</p></div><button className="ghost-link" onClick={onRetry} disabled={loading}>Retry</button></div> : <>
      {error && <div className="home-health-stale" role="status"><span>Showing last-known library status.</span><button className="home-section-link" onClick={onRetry} disabled={loading}>Retry</button></div>}
      {Number(stats.total_files) === 0 ? <div className="home-health-state"><HardDrive size={25} /><div><strong>Your local library is empty</strong><p>Add your media folders to start organizing your collection.</p></div><button className="ghost-link" onClick={onOpenLibrary}>Add folders<ArrowRight size={15} /></button></div> : <div className="health-cards">{cards.map(card => {
        const Icon = card.icon;
        const Card = card.tab ? 'button' : 'article';
        return <Card key={card.label} type={card.tab ? 'button' : undefined} className={cx('health-card', card.tab && 'health-card-action', `tone-${card.tone}`)} onClick={card.tab ? () => onOpenCleanup(card.tab) : undefined}><Icon size={18} /><strong>{formatCount(card.value)}</strong><span>{card.label}</span><small>{card.detail}</small></Card>;
      })}</div>}
      {updatedAt && <small className="home-health-freshness">{loading ? 'Refreshing…' : `Refreshed ${new Date(updatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`}</small>}
    </>}
  </section>;
}

const RELEASE_LABELS = { all: 'All', available: 'Available', monitoring: 'Monitoring', awaiting: 'Awaiting release', owned: 'Owned' };

function releaseStatus(movie) {
  if (movie.status === 'available' || movie.status === 'owned') return movie.status;
  return isUnreleasedMovie(movie) ? 'awaiting' : 'monitoring';
}

function ReleasePanel({ followed, checking, onScan, onSelectMovie, onDownload, downloadTrigger, preparing }) {
  const [filter, setFilter] = useState('all');
  const listRef = useRef(null);
  const sorted = sortFollowedReleases(followed);
  const available = sorted.filter(movie => releaseStatus(movie) === 'available');
  const visible = sorted.filter(movie => filter === 'all' || releaseStatus(movie) === filter);
  return (
    <section className="release-panel">
      <p className="screen-kicker">Release watchlist</p>
      <div className="section-heading">
        <h3>Followed movies</h3>
        <div className="release-heading-actions">
          <Tooltip title="Download all available movies" description="Uses CP's shared bulk source review, regardless of the active filter.">
            <button ref={downloadTrigger} type="button" className="release-sync-button release-download-button"
              aria-label="Download all available followed movies" disabled={!available.length || preparing} onClick={() => onDownload(available)}>
              {preparing ? <Loader2 className="spin" size={17} /> : <Download size={17} />}
            </button>
          </Tooltip>
          <span className={cx('release-available-indicator', available.length > 0 && 'release-available-indicator-hot')}
            role="img" aria-label={`${formatCount(available.length)} available followed movies`}>
            <Bell size={18} aria-hidden="true" /><span className="release-available-badge" aria-hidden="true">{formatCount(available.length)}</span>
          </span>
          <button
            type="button"
            className="release-sync-button"
            onClick={onScan}
            disabled={checking}
            aria-label={checking ? 'Scanning followed releases' : 'Scan followed releases'}
            title={checking ? 'Scanning followed releases' : 'Scan followed releases'}
          >
            <RefreshCw className={checking ? 'spin' : ''} size={17} />
          </button>
          <span className="release-filter-count" aria-live="polite" aria-label={`${formatCount(visible.length)} movies in ${RELEASE_LABELS[filter]}`}>{formatCount(visible.length)}</span>
          <SearchModeSelect className="release-status-filter" aria-label="Filter followed movies" value={filter}
            onChange={event => { setFilter(event.target.value); listRef.current?.scrollTo({ top: 0 }); }}>
            {['all', 'available', 'monitoring', 'awaiting'].map(value => <option key={value} value={value}>{RELEASE_LABELS[value]}</option>)}
          </SearchModeSelect>
        </div>
      </div>
      <div className="release-list" ref={listRef}>
        {visible.length ? visible.map((movie, index) => (
          <button
            className={cx('release-item', `release-item-${movie.status || 'watching'}`, `release-status-${releaseStatus(movie)}`)}
            key={`${movie.tmdb_id || movie.title}-${index}`}
            onClick={() => onSelectMovie(movie)}
            type="button"
          >
            <span className="release-pulse" />
            <span>
              <strong dir="auto">{movieDisplayTitle(movie)}</strong>
              <small>{movie.year || 'Unknown year'}</small>
            </span>
            <em>{RELEASE_LABELS[releaseStatus(movie)]}</em>
          </button>
        )) : (
          <WorkspaceEmptyState size="compact" >
            <strong>{followed.length ? 'No followed releases in this filter.' : 'No followed releases yet.'}</strong>
            <span>{followed.length ? 'Choose another filter to see your followed movies.' : 'Use Follow on a Discover card to watch for a proper WEBRip, Blu-ray, or BDRip copy.'}</span>
          </WorkspaceEmptyState>
        )}
      </div>
    </section>
  );
}
