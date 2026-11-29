import { useEffect, useRef, useState } from 'react';
import { recordWebLaunch, saveWebCheckpoint, webMovieTarget } from '../api/webHistory.js';
import { useAIProvider } from '../features/ai/AIProviderContext.jsx';
import useAIJob from '../features/ai/useAIJob.js';
import { jobIsRunning } from '../features/ai/aiClient.js';
import Button, { ActionLink } from './ui/Button.jsx';
import WorkspaceEmptyState from './WorkspaceEmptyState.jsx';
import StreamSourceList from './StreamSourceList.jsx';
import { formatVideoDuration } from './YouTubeVideoResults.jsx';

const messages = {
  movie_streaming_disabled: 'Enable Movie web streaming in Settings to search for this film.',
  movie_identity_required: 'This movie needs a TMDB identity before CP can search for it.',
  movie_metadata_unavailable: 'CP could not load this movie’s public details. Check the TMDB connection in Settings.',
  tmdb_required: 'Add a TMDB key in Settings so CP can identify this movie.',
  select_chatgpt_in_settings: 'Select ChatGPT in Settings to use web search.',
  account_disconnected: 'Connect your ChatGPT account in Settings to use web search.',
  consent_required: 'Enable permission for the connected ChatGPT account in Settings to use web search.',
  model_required: 'Choose a ChatGPT model in Settings to use web search.',
  web_search_unavailable: 'Web search is unavailable for this account or model.',
  web_search_unverified: 'CP could not confirm that ChatGPT searched the web.',
  stream_pages_unavailable: 'CP could not read the watch pages to verify these results.',
  invalid_research_result: 'ChatGPT returned an unreadable search result.',
  inference_deadline: 'Web search timed out.',
};

const explain = reason => messages[reason] || reason?.replaceAll('_', ' ');
const receiptUrl = (payload, account) => '/api/ai/movie-stream-search/receipt?' +
  new URLSearchParams({ tmdb_id: payload.tmdb_id, request_key: payload.request_key, account_id: account });

export function useMovieWebSearch(movie, enabled) {
  const ai = useAIProvider();
  const feature = ai.feature('F7');
  const tmdbId = String(movie?.tmdb_id || '');
  const search = useAIJob('F7', tmdbId, { dialogReceipt: receiptUrl,
    enabled: Boolean(movie && enabled && feature?.ready && ai.provider === 'chatgpt') });
  let setup = '';
  if (!enabled) setup = messages.movie_streaming_disabled;
  else if (!/^[1-9][0-9]{0,10}$/.test(tmdbId)) setup = messages.movie_identity_required;
  else if (!ai.config) setup = ai.error || 'Loading AI settings…';
  else if (ai.provider !== 'chatgpt') setup = messages.select_chatgpt_in_settings;
  else if (!feature?.ready) setup = explain(feature?.reason) || 'Check ChatGPT web search availability in Settings.';

  function start() {
    if (!setup) search.start('/api/ai/movie-stream-search', { tmdb_id: tmdbId }, { followUp: false }).catch(() => {});
  }
  return { ...search, setup, start };
}

function canSeek(video, time) {
  for (let i = 0; i < video.seekable.length; i++) {
    const start = video.seekable.start(i), end = video.seekable.end(i);
    if (end > start && start <= time && end >= time) return true;
  }
  return false;
}

function canResumeWholeFilm(video) {
  return video.seekable.length === 1 && video.seekable.start(0) <= 0.05
    && video.seekable.end(0) >= video.duration - 0.05;
}

const videoErrors = {
  short: 'This video is shorter than the expected film runtime.',
  failed: 'CP could not play this video.',
  changed: 'This video has a different runtime from the saved version.',
};

export function ResultPlayer({ item, Player, onBack, onWebsite, onPlayingSource, initialPosition = 0,
  originalDuration, onUnavailable, playOnReady = false }) {
  const [mediaState, setMediaState] = useState('loading');
  const pendingSeek = useRef(initialPosition / 1000);
  const seekStarted = useRef(false);
  const videoRef = useRef(null);
  const session = useRef(null);
  const sequence = useRef(0);
  const lastSaved = useRef(0);
  const lastMeasurement = useRef(null);
  const expected = item.expected_duration_seconds || item.duration_seconds;

  function checkpoint(video, event = 'checkpoint', force = true) {
    if (!session.current || pendingSeek.current || video.seeking || !expected || !Number.isFinite(video.duration)
      || !Number.isFinite(video.currentTime) || video.duration < expected * 0.92
      || (!(event === 'ended' && video.ended) && !canResumeWholeFilm(video))) return;
    const measurement = { event, measured_at_ms: Date.now(),
      position_ms: Math.round(video.currentTime * 1000), duration_ms: Math.round(video.duration * 1000) };
    lastMeasurement.current = measurement;
    if (!force && Date.now() - lastSaved.current < 15000) return;
    const seq = ++sequence.current;
    lastSaved.current = Date.now();
    session.current.then(source => saveWebCheckpoint(source, seq, measurement));
  }

  useEffect(() => () => {
    const measurement = lastMeasurement.current;
    if (measurement && session.current) {
      const seq = ++sequence.current;
      session.current.then(source => saveWebCheckpoint(source, seq, measurement));
    }
  }, []);
  useEffect(() => {
    if (mediaState !== 'restoring') return undefined;
    const timeout = window.setTimeout(() => setMediaState('seek-failed'), 8000);
    return () => window.clearTimeout(timeout);
  }, [mediaState]);
  useEffect(() => {
    if (playOnReady && mediaState === 'ready') videoRef.current?.play().catch(() => {});
  }, [playOnReady, mediaState]);
  useEffect(() => {
    if (videoErrors[mediaState]) onUnavailable?.(videoErrors[mediaState]);
  }, [mediaState, onUnavailable]);

  function restore(video) {
    if (!pendingSeek.current || seekStarted.current || !canSeek(video, pendingSeek.current)) return;
    seekStarted.current = true;
    video.currentTime = pendingSeek.current;
  }
  function readMetadata(event) {
    const video = event.currentTarget;
    if (!video.videoWidth || !video.videoHeight || !Number.isFinite(video.duration) || video.duration <= 0) {
      setMediaState('failed');
    } else if (originalDuration > 0 && Math.abs(video.duration * 1000 - originalDuration) > 2000) {
      setMediaState('changed');
    } else if (expected > 0 && video.duration < expected * 0.92) {
      setMediaState('short');
    } else if (pendingSeek.current) {
      setMediaState('restoring');
      restore(video);
    } else {
      setMediaState('ready');
    }
  }
  return <>
    {(onBack || onWebsite) && <div className="youtube-search-controls">
      {onBack && <Button type="button" onClick={onBack}>Back to results</Button>}
      {item.url && onWebsite && <ActionLink href={item.url} target="_blank" rel="noopener noreferrer" onClick={onWebsite}>Open website</ActionLink>}
    </div>}
    {item.mode === 'embed' ? <Player title={item.title} embedUrl={item.play_url} />
      : videoErrors[mediaState] ? <WorkspaceEmptyState role="alert" title={videoErrors[mediaState]}
        description={item.url ? 'Try the watch page or choose another result.' : 'Choose another result to continue.'} />
        : <>
          {mediaState === 'loading' && <p className="stream-source-status" role="status">Checking video metadata…</p>}
          {mediaState === 'restoring' && <p className="stream-source-status" role="status">Restoring saved position…</p>}
          {mediaState === 'seek-failed' && <WorkspaceEmptyState role="alert" title="This video could not reach the saved position."
            actions={<><Button onClick={() => {
              seekStarted.current = false;
              setMediaState('loading');
              videoRef.current.load();
            }}>Retry</Button><Button onClick={() => {
              pendingSeek.current = 0;
              videoRef.current.currentTime = 0;
              setMediaState('ready');
            }}>Start from the beginning</Button></>} />}
          <div className="trailer-player-shell stream-player-shell"><video ref={videoRef} preload="metadata" controls={mediaState === 'ready'}
            tabIndex={0} aria-label={item.title} src={item.play_url} onLoadedMetadata={readMetadata}
            onCanPlay={e => restore(e.currentTarget)} onProgress={e => restore(e.currentTarget)}
            onSeeked={e => {
              const video = e.currentTarget;
              if (pendingSeek.current) {
                if (Math.abs(video.currentTime - pendingSeek.current) > 2) { setMediaState('seek-failed'); return; }
                pendingSeek.current = 0;
                setMediaState('ready');
              }
              checkpoint(video);
            }}
            onPlaying={e => {
              if (mediaState !== 'ready') { e.currentTarget.pause(); return; }
              if (!session.current && expected > 0) session.current = Promise.resolve(onPlayingSource?.(canResumeWholeFilm(e.currentTarget)));
              checkpoint(e.currentTarget);
            }}
            onTimeUpdate={e => checkpoint(e.currentTarget, 'checkpoint', false)}
            onPause={e => checkpoint(e.currentTarget)} onEnded={e => checkpoint(e.currentTarget, 'ended')}
            onError={() => setMediaState('failed')} /></div>
        </>}
  </>;
}

export default function MovieWebSearchSource({ movie, search, Player }) {
  const [selected, setSelected] = useState(null);
  const { job, error, busy, setup, start, cancel, reload } = search;
  const retry = <Button type="button" onClick={start}>Retry search</Button>;
  const running = busy || jobIsRunning(job);
  const failure = explain(error || (job?.state === 'failed' && job.message) || '');
  const items = job?.output?.items || [];
  function remember(item, mode, seekable) {
    return recordWebLaunch(webMovieTarget(movie), { kind: 'research', result_id: item.id, job_id: job.id, mode, seekable });
  }
  function select(item) {
    if (item.mode === 'embed') remember(item, 'embed');
    setSelected(item);
  }
  let content;
  if (setup) content = <WorkspaceEmptyState role="status" title="Just find it AI" description={setup} />;
  else if (error && jobIsRunning(job)) content = <WorkspaceEmptyState role="alert" title="Could not check search status"
    description={failure} actions={<><Button type="button" onClick={reload}>Check status</Button>
      <Button type="button" onClick={cancel}>Cancel search</Button></>} />;
  else if (failure || job?.state === 'failed') content = <WorkspaceEmptyState role="alert" title="Search failed"
    description={failure || 'The web search could not finish.'} actions={retry} />;
  else if (running) content = <WorkspaceEmptyState role="status" title="Searching the web for this film…"
    actions={<Button type="button" onClick={cancel}>Cancel search</Button>} />;
  else if (job?.state === 'cancelled') content = <WorkspaceEmptyState role="status" title="Search cancelled" actions={retry} />;
  else if (job?.state === 'completed' && items.length) {
    content = <StreamSourceList onChoose={select} items={items.map(item => {
      const website = item.mode === 'website';
      const action = website ? 'Open website' : 'Play in CP';
      return { id: item.id, title: item.title, value: item, href: website ? item.url : null, actionText: action,
        actionLabel: `${action} · ${item.title} · ${item.host}`, status: item.status, onOpen: () => remember(item, 'browser'),
        detail: [item.host, item.audio ? `Audio · ${item.audio}` : 'Audio unknown',
          item.duration_seconds > 0 && formatVideoDuration(item.duration_seconds), item.detail].filter(Boolean).join(' · ') };
    })} />;
  } else if (job?.state === 'completed') content = <WorkspaceEmptyState role="status" title="No verified full-film results" actions={retry} />;
  else content = <WorkspaceEmptyState title="Just find it AI" actions={retry} />;

  return <div className="youtube-movie-source">
    {selected && !setup && items.includes(selected) ? <ResultPlayer key={selected.id} item={selected} Player={Player}
      onBack={() => setSelected(null)} onPlayingSource={seekable => remember(selected, 'video', seekable)}
      onWebsite={() => remember(selected, 'browser')} />
      : <div className="stream-source-stage">{content}</div>}
  </div>;
}
