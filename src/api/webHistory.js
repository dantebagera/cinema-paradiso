import { fetchJson } from './client.js';
import { stopIPTVForWebPlayback } from '../features/iptv/useIPTVPlaybackSession.js';

function post(action, data) {
  return fetchJson('/api/web-history/' + action, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data), keepalive: true,
    signal: AbortSignal.timeout(action === 'resolve' ? 45000 : 5000),
  });
}

const changed = () => window.dispatchEvent(new Event('cp-continue-watching-changed'));
const failed = error => window.dispatchEvent(new CustomEvent('cp-web-history-error', { detail: error.message }));

export function webMovieTarget(movie) {
  return { media_type: 'movie', title: movie.title, poster_url: movie.poster_url,
    tmdb_id: movie.tmdb_id, imdb_id: movie.imdb_id };
}

let lastIntent = 0;
export function recordWebLaunch(target, choice) {
  // Stable ordering within a millisecond, including two explicit clicks on the same source.
  lastIntent = Math.max(Date.now() * 1000, lastIntent + 1);
  return post('launch', { ...target, ...choice, intent: lastIntent }).then(entry => {
    if (entry.source) changed();
    return entry.source;
  }).catch(error => { failed(error); return null; });
}

export function saveWebCheckpoint(source, sequence, measurement) {
  if (!source) return;
  return post('progress', { ...source, sequence, ...measurement })
    .then(result => { if (result.saved) changed(); }).catch(failed);
}

let openSequence = 0;
let reservedPopup = null;

export function cancelPendingWebOpen() {
  openSequence++;
  reservedPopup?.close();
  reservedPopup = null;
}

async function openWebDestination(mode, resolve, opened, setStreamModal, restart) {
  // Reserve the browser destination inside the original click for browsers that block delayed popups.
  cancelPendingWebOpen();
  const request = openSequence;
  const popup = mode === 'browser' ? window.open('about:blank', '_blank') : null;
  reservedPopup = popup;
  if (popup) popup.opener = null;
  try {
    const saved = await resolve();
    if (request !== openSequence) { popup?.close(); return; }
    await stopIPTVForWebPlayback();
    if (request !== openSequence) { popup?.close(); return; }
    const title = [saved.title, saved.episode_label].filter(Boolean).join(' · ');
    if (saved.mode === 'browser') {
      if (popup) {
        popup.location.replace(saved.url);
        reservedPopup = null;
        await opened();
      } else {
        setStreamModal({ title, embedUrl: saved.url, mode: 'browser',
          onExternalOpen: () => opened().catch(failed), requestId: `web-open-${request}` });
      }
      return;
    }
    const source = await opened();
    if (request !== openSequence) return;
    setStreamModal({ title, embedUrl: saved.url, mode: saved.mode, sandboxed: saved.sandboxed,
      directItem: saved.mode === 'video' ? saved.item : null, savedSource: source,
      originalDuration: saved.duration_ms,
      initialPosition: restart ? 0 : saved.position_ms || 0, requestId: `web-open-${request}` });
  } catch (error) {
    if (request !== openSequence) return;
    reservedPopup?.close();
    reservedPopup = null;
    throw error;
  }
}

export function openWebEpisode(series, target, config, url, setStreamModal) {
  const mode = config.tv_stream_mode || 'embed';
  const opened = async () => {
    recordWebLaunch({
      media_type: 'tv', tmdb_id: target.tmdb_id, title: series.title, poster_url: series.poster_url,
      season_number: target.season_number, episode_number: target.episode_number, episode_title: target.title,
    }, { kind: 'template', provider_id: config.tv_streamer_id || config.provider,
      template: config.tv_url_template, mode });
  };
  return openWebDestination(mode, () => ({ title: series.title, episode_label: [target.code, target.title].filter(Boolean).join(' '),
    url, mode, sandboxed: config.tv_stream_sandboxed }), opened, setStreamModal);
}

export function reopenWebHistory(item, { restart = false } = {}, setStreamModal) {
  const opened = async () => {
    const entry = await post('opened', item.source);
    changed();
    return entry.source;
  };
  return openWebDestination(item.open_mode, () => post('resolve', item.source), opened, setStreamModal, restart);
}
