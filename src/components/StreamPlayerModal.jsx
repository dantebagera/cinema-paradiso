import Button, { ActionLink } from './ui/Button.jsx';
import DialogShell, { DialogHeader } from './ui/DialogShell.jsx';
import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Loader2, X } from 'lucide-react';
import { fetchJson } from '../api/client.js';
import { recordWebLaunch, webMovieTarget } from '../api/webHistory.js';
import { buildStreamTemplateUrl, canResolveMovieStreamTemplate, streamTemplateTokens } from '../utils/appUtils.js';
import usePlayerDialog from '../hooks/usePlayerDialog.js';
import useIPTVMovieAvailability from '../hooks/useIPTVMovieAvailability.js';
import { getMovieStreamingSources, invalidateMovieAvailability } from '../api/iptvAvailability.js';
import useIPTVPlaybackSession from '../features/iptv/useIPTVPlaybackSession.js';
import IPTVPlayer from '../features/iptv/IPTVPlayer.jsx';
import IPTVSourceList from '../features/iptv/IPTVSourceList.jsx';
import YouTubeMovieSource from './YouTubeMovieSource.jsx';
import MovieWebSearchSource, { ResultPlayer, useMovieWebSearch } from './MovieWebSearchSource.jsx';
import StreamSourceList from './StreamSourceList.jsx';
import './streamPlayer.css';

export function WebStreamPlayer({ embedUrl, title, sandboxed = false }) {
  const [visible, setVisible] = useState(true);
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    setVisible(true);
    setSlow(false);
    const slowTimer = window.setTimeout(() => setSlow(true), 12000);
    const hideTimer = window.setTimeout(() => setVisible(false), 30000);
    return () => { window.clearTimeout(slowTimer); window.clearTimeout(hideTimer); };
  }, [embedUrl]);
  return <div className="trailer-player-shell stream-player-shell">
    {visible && <div className="stream-loading-overlay" role="status" aria-live="polite">
      <Loader2 size={28} className="spin" /><strong>Loading stream page...</strong>
      <span className="stream-loading-bar" aria-hidden="true"><span /></span>
      <small>{slow ? 'The streaming page is taking longer than usual. You can keep waiting or close the player.'
        : 'The streaming page can take a moment to load.'}</small>
    </div>}
    <iframe key={embedUrl} title={`${title} stream`} src={embedUrl}
      sandbox={sandboxed ? 'allow-scripts allow-presentation' : undefined}
      allow="autoplay; fullscreen; picture-in-picture; encrypted-media"
      onLoad={() => setVisible(false)} allowFullScreen />
  </div>;
}

export function StreamPlayerDialog({ title, label = 'Stream', kicker = 'Streaming', headerActions, onClose, children }) {
  const dialogRef = usePlayerDialog(onClose);
  return <div className="modal-backdrop trailer-backdrop" role="presentation" onClick={onClose}>
    <DialogShell ref={dialogRef} size="stream" className="trailer-dialog stream-dialog" role="dialog" aria-modal="true"
      aria-label={`${label} ${title}`} onClick={event => event.stopPropagation()}>
      <DialogHeader className="trailer-dialog-header">
        <div><p className="screen-kicker">{kicker}</p><h2 dir="auto">{title}</h2></div>
        {headerActions}
        <Button size="icon" type="button" className="inspector-close" onClick={onClose} aria-label={`Close ${label.toLowerCase()}`}><X size={18} /></Button>
      </DialogHeader>
      {children}
    </DialogShell>
  </div>;
}

export default function StreamPlayerModal({ state, config = {}, onClose }) {
  const title = [state.title, state.year].filter(Boolean).join(' ');
  const [web, setWeb] = useState(state.embedUrl ? { url: state.embedUrl, sandboxed: state.sandboxed,
    mode: state.mode, onOpen: state.onExternalOpen } : null);
  const [discovery, setDiscovery] = useState('');
  const research = useMovieWebSearch(state.movie, config.enabled);
  const [versions, setVersions] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(null);
  const session = useIPTVPlaybackSession();
  const availability = useIPTVMovieAvailability([state.movie?.tmdb_id],
    Boolean(state.movie) && !web && !session.playback);
  useEffect(() => () => request.current?.abort(), []);
  const webSources = config.enabled ? config.movie_sources || [] : [];
  const selectableWebSources = webSources.filter(source => canResolveMovieStreamTemplate(source.url_template, state.movie));
  const providers = availability.loading && !availability.providers?.length
    ? (config.iptv_providers || []).map(provider => ({ ...provider, state: 'checking' }))
    : availability.providers || [];
  const matched = providers.filter(provider => provider.state === 'ready' && provider.matches?.[String(state.movie?.tmdb_id)]);
  const other = providers.filter(provider => !matched.includes(provider));

  function beginRequest() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setError('');
    setBusy(true);
    return controller;
  }

  async function chooseWeb(source) {
    const controller = beginRequest();
    try {
      await session.stopActive();
      const ids = { tmdb_id: state.movie?.tmdb_id, imdb_id: state.movie?.imdb_id };
      if (streamTemplateTokens(source.url_template).includes('imdb_id') && !ids.imdb_id) {
        if (!ids.tmdb_id) throw new Error('Missing TMDB ID for IMDb lookup');
        const data = await fetchJson(`/api/tmdb/imdb_id?tmdb_id=${encodeURIComponent(ids.tmdb_id)}`, { signal: controller.signal });
        ids.imdb_id = data.imdb_id;
      }
      const url = buildStreamTemplateUrl(source.url_template, ids);
      if (!controller.signal.aborted) {
        setVersions(null);
        const remember = () => recordWebLaunch({ ...webMovieTarget(state.movie), ...ids },
          { kind: 'template', provider_id: source.id, template: source.url_template, mode: source.mode || 'embed' });
        if (source.mode !== 'browser') remember();
        setWeb({ url, mode: source.mode, sandboxed: source.sandboxed, onOpen: remember });
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function playVersion(provider, source) {
    const controller = beginRequest();
    try {
      const fresh = await getMovieStreamingSources(provider.provider_id, state.movie.tmdb_id, { signal: controller.signal });
      const current = fresh.items.find(item => item.source_key === source.source_key && item.available);
      if (!current) throw new Error('This version is no longer in the saved catalog. Choose another source.');
      await session.start(provider.provider_id, {
        kind: 'movie', item_id: current.item_id, extension: current.container_extension,
        title: current.name || state.title,
      });
      if (!controller.signal.aborted) setVersions(null);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function chooseProvider(provider) {
    const controller = beginRequest();
    try {
      const result = await getMovieStreamingSources(provider.provider_id, state.movie.tmdb_id, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const sources = result.items.filter(source => source.available);
      if (!sources.length) throw new Error('This movie is no longer in the saved catalog.');
      if (sources.length === 1) {
        await playVersion(provider, sources[0]);
      } else {
        setVersions({ provider, sources: result.items });
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function changeSource() {
    request.current?.abort();
    setWeb(null);
    if (discovery === 'research') research.newSession();
    setDiscovery('');
    setVersions(null);
    setBusy(false);
    setError('');
    try { await session.stop(); } catch (failure) { setError(failure.message); }
  }

  function retryAvailability() {
    invalidateMovieAvailability();
    window.dispatchEvent(new Event('cp-iptv-catalog-changed'));
  }

  function providerRow(provider, available) {
    return { id: 'iptv-' + provider.provider_id, disabled: !available, hideUnavailable: true,
      highlighted: provider.provider_id === state.highlightedProviderId,
      value: () => chooseProvider(provider), title: provider.name, detail: available ? 'In catalog'
        : provider.state === 'checking' ? 'Checking saved catalog'
          : provider.state === 'unknown' ? 'Catalog unavailable' : 'Not in saved catalog' };
  }

  async function chooseDiscovery(source) {
    const controller = beginRequest();
    try {
      await session.stopActive();
      if (controller.signal.aborted) return;
      setDiscovery(source);
      if (source === 'research') research.start();
    } catch (failure) { if (!controller.signal.aborted) setError(failure.message); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const choices = [
    ...matched.map(provider => providerRow(provider, true)),
    ...webSources.map(source => ({ id: 'web-' + source.id, value: () => chooseWeb(source), title: source.label,
      disabled: !selectableWebSources.includes(source), hideUnavailable: true,
      detail: selectableWebSources.includes(source) ? 'Availability unknown' : 'Movie identity unavailable' })),
    ...(config.enabled ? [{ id: 'youtube', title: 'YouTube', detail: 'Find full movies · runtime ±5%',
      disabled: !state.movie?.tmdb_id, hideUnavailable: true, value: () => chooseDiscovery('youtube') }] : []),
    ...(state.movie ? [{ id: 'research', title: 'Just find it AI', disabled: !config.enabled, hideUnavailable: true,
      detail: research.setup || 'Search public websites for the full film', value: () => chooseDiscovery('research') }] : []),
    ...other.map(provider => providerRow(provider, false)),
  ];
  const canChangeSource = state.movie && (web || session.playback || versions || discovery);
  return <StreamPlayerDialog title={title} onClose={onClose}
    headerActions={canChangeSource && <Button type="button" onClick={changeSource}>Change source</Button>}>
      {state.directItem ? <ResultPlayer item={state.directItem} Player={WebStreamPlayer}
        initialPosition={state.initialPosition} originalDuration={state.originalDuration}
        playOnReady onPlayingSource={() => state.savedSource} onUnavailable={state.onSourceUnavailable} />
        : discovery === 'research' ? <MovieWebSearchSource movie={state.movie} search={research} Player={WebStreamPlayer} />
        : discovery === 'youtube' ? <YouTubeMovieSource movie={state.movie} Player={WebStreamPlayer} />
        : web?.mode === 'browser' ? <div className="stream-source-stage">
          <ActionLink href={web.url} target="_blank" rel="noopener noreferrer" onClick={web.onOpen}>Open in browser</ActionLink>
        </div>
        : web ? <WebStreamPlayer embedUrl={web.url} title={title} sandboxed={web.sandboxed} />
        : session.playback ? <IPTVPlayer playback={session.playback} />
          : <div className="stream-source-stage">
            {(error || availability.error) && <div className="stream-source-error" role="alert">
              <AlertTriangle size={18} /><span>{error || availability.error}</span>
              <Button type="button"  onClick={retryAvailability}>Retry</Button>
            </div>}
            {versions ? <IPTVSourceList sources={versions.sources} disabled={busy}
              onChoose={source => playVersion(versions.provider, source)} />
              : <StreamSourceList items={choices} onChoose={choose => choose()} disabled={busy} />}
            {(busy || session.loading || availability.loading) && <div className="stream-source-status" role="status">
              <Loader2 size={18} className="spin" />{busy || session.loading ? 'Preparing selected source...' : 'Checking saved catalog...'}
            </div>}
            {!busy && !availability.loading && !matched.length && !selectableWebSources.length && !(config.enabled && state.movie?.tmdb_id) && !versions &&
              <div className="stream-source-status"><span>No streaming source available</span>
                <Button type="button"  onClick={retryAvailability}>Retry</Button></div>}
          </div>}
  </StreamPlayerDialog>;
}
