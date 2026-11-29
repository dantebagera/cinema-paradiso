import playerModuleUrl from 'virtual:iptv-player-url';
import { AlertTriangle, Loader2, Radio, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { iptvApi } from '../../api/iptv.js';

let playerModule;
let failedLoads = 0;

function loadPlayerModule() {
  if (!playerModule) {
    const url = new URL(playerModuleUrl, import.meta.url);
    if (failedLoads) url.searchParams.set('retry', String(failedLoads));
    playerModule = import(/* @vite-ignore */ url.href).catch(error => {
      failedLoads++;
      playerModule = undefined;
      throw error;
    });
  }
  return playerModule;
}

export default function IPTVPlayer({ playback, compact = false, onClose, onUnavailable }) {
  const videoRef = useRef(null);
  const [state, setState] = useState('loading');
  const [error, setError] = useState('');

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !playback?.token) return undefined;
    let hls;
    let closed = false;
    let moduleRetryTimer;
    let retriedModule = false;
    let recoveryTimer;
    let startupTimer;
    let playbackStarted = false;
    let networkRecoveryAttempts = 0;
    let mediaRecoveryAttempts = 0;
    const live = playback.kind === 'live';
    let sequence = 0;
    let played = false;
    let ended = false;
    let lastRequest = Promise.resolve();
    let flush;
    const report = (event) => {
      if (!played || ended || flush || !Number.isFinite(video.currentTime)) return lastRequest;
      if (live && event !== 'playing') return lastRequest;
      const position = live ? 0 : (playback.timeline_origin || 0) + video.currentTime;
      const payload = {
        token: playback.token, parent_id: playback.parent_id || '', sequence: ++sequence,
        event, position_seconds: position,
      };
      const send = () => iptvApi.history(playback.provider_id, playback.kind, playback.item_id, payload);
      lastRequest = send().catch(failure => {
        if (live && (!failure.status || failure.status >= 500)) return send();
        throw failure;
      }).then(result => {
        if (result.changed) window.dispatchEvent(new Event('cp-continue-watching-changed'));
      }).catch(() => {});
      return lastRequest;
    };
    const onPlaying = () => {
      if (played) return;
      played = true;
      report('playing');
    };
    const onPause = () => { if (!video.ended && !video.error) report('pause'); };
    const onSeeked = () => report('seeked');
    const onEnded = () => { report('ended'); ended = true; };
    const flushHistory = () => {
      if (!flush) flush = report('close');
      return flush;
    };
    playback.flushHistory = flushHistory;
    video.addEventListener('playing', onPlaying);
    video.addEventListener('pause', onPause);
    video.addEventListener('seeked', onSeeked);
    video.addEventListener('ended', onEnded);
    window.addEventListener('pagehide', flushHistory);
    const timer = live ? null : window.setInterval(() => {
      if (!video.paused && !video.seeking) report('checkpoint');
    }, 20000);
    const startPlayback = () => {
      if (playbackStarted) return;
      playbackStarted = true;
      window.clearTimeout(startupTimer);
      setState('ready');
      setError('');
      video.play().catch(() => {});
    };
    const tryStartLivePlayback = (force = false) => {
      if (!video.buffered.length) {
        if (force) {
          setState('error');
          setError('The provider is not sending enough data to start this channel.');
        }
        return;
      }
      const index = video.buffered.length - 1;
      const bufferedSeconds = video.buffered.end(index) - Math.max(video.currentTime, video.buffered.start(index));
      if (force || bufferedSeconds >= 12) startPlayback();
    };
    const playbackFailed = message => {
      setState('error');
      setError(message);
      onUnavailable?.(new Error(message));
    };
    const onNativeFailure = () => playbackFailed('The provider stream could not be played.');
    const onNativeMetadata = () => startPlayback();
    function attachPlayer({ default: Hls }) {
      if (closed) return;
      if (Hls.isSupported()) {
        hls = new Hls(live ? {
          initialLiveManifestSize: 1,
          liveSyncDuration: 12,
          liveMaxLatencyDuration: 30,
          maxBufferLength: 30,
          backBufferLength: 30,
          lowLatencyMode: false
        } : { maxBufferLength: 60, startPosition: 0 });
        hls.loadSource(playback.manifest_url);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, () => {
          if (live) {
            startupTimer = window.setTimeout(() => tryStartLivePlayback(true), 15000);
          } else {
            startPlayback();
          }
        });
        hls.on(Hls.Events.FRAG_LOADED, () => {
          networkRecoveryAttempts = 0;
        });
        hls.on(Hls.Events.FRAG_BUFFERED, () => {
          if (!playbackStarted && live) {
            tryStartLivePlayback();
          } else if (playbackStarted && live) {
            setState('ready');
            setError('');
            video.play().catch(() => {});
          }
        });
        hls.on(Hls.Events.ERROR, (_, data) => {
          if (!data.fatal) return;
          if (live && data.type === Hls.ErrorTypes.NETWORK_ERROR && networkRecoveryAttempts < 3) {
            networkRecoveryAttempts += 1;
            setState('loading');
            window.clearTimeout(recoveryTimer);
            recoveryTimer = window.setTimeout(() => hls?.startLoad(), networkRecoveryAttempts * 1000);
            return;
          }
          if (live && data.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRecoveryAttempts < 2) {
            mediaRecoveryAttempts += 1;
            hls.recoverMediaError();
            return;
          }
          playbackFailed('This provider stream stopped or uses an unsupported codec.');
        });
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.src = playback.manifest_url;
        video.addEventListener('loadedmetadata', onNativeMetadata, { once: true });
        video.addEventListener('error', onNativeFailure);
      } else {
        playbackFailed('HLS playback is not supported by this browser.');
      }
    }
    function clearModuleRetry() {
      window.clearTimeout(moduleRetryTimer);
      window.removeEventListener('focus', prepare);
      window.removeEventListener('online', prepare);
    }
    function prepare() {
      clearModuleRetry();
      setState('loading');
      setError('');
      loadPlayerModule().then(attachPlayer).catch(() => {
        if (closed) return;
        hls?.destroy();
        hls = undefined;
        setState('error');
        if (!retriedModule) {
          retriedModule = true;
          setError('Could not load the IPTV player. Retrying…');
          moduleRetryTimer = window.setTimeout(prepare, 1500);
        } else {
          setError('Could not load the IPTV player. Reconnect or return to this tab to retry.');
          window.addEventListener('focus', prepare);
          window.addEventListener('online', prepare);
        }
      });
    }
    if (playback.manifest_url) prepare();
    return () => {
      flushHistory();
      video.removeEventListener('playing', onPlaying);
      video.removeEventListener('pause', onPause);
      video.removeEventListener('seeked', onSeeked);
      video.removeEventListener('ended', onEnded);
      window.removeEventListener('pagehide', flushHistory);
      window.clearInterval(timer);
      closed = true;
      clearModuleRetry();
      window.clearTimeout(recoveryTimer);
      window.clearTimeout(startupTimer);
      video.removeEventListener('loadedmetadata', onNativeMetadata);
      video.removeEventListener('error', onNativeFailure);
      hls?.destroy();
      video.removeAttribute('src');
      video.load();
    };
  }, [playback, onUnavailable]);

  return (
    <section className={`iptv-player ${compact ? 'iptv-player-compact' : ''}`} aria-label={`Playing ${playback?.title || 'IPTV stream'}`}>
      <div className="iptv-player-stage">
        {playback ? <video ref={videoRef} controls playsInline /> : (
          <div className="iptv-player-empty"><Radio size={38} /><strong>Select something to watch</strong><span>Playback stays inside Cinema Paradiso.</span></div>
        )}
        {playback && state === 'loading' ? <div className="iptv-player-state"><Loader2 className="spin" size={22} /><span>Preparing provider stream...</span></div> : null}
        {playback && state === 'error' ? <div className="iptv-player-state iptv-player-error"><AlertTriangle size={22} /><span>{error}</span></div> : null}
        {playback && onClose ? <button type="button" className="iptv-player-close" onClick={onClose} aria-label="Close IPTV player" title="Close"><X size={18} /></button> : null}
      </div>
      {playback ? <div className="iptv-now-playing"><span>{playback.kind === 'live' ? 'Live now' : 'Now playing'}</span><strong dir="auto">{playback.title}</strong></div> : null}
    </section>
  );
}
