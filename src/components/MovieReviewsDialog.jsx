import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { fetchJson } from '../api/client.js';
import { toYouTubeEmbedUrl } from '../utils/appUtils.js';
import { StreamPlayerDialog, WebStreamPlayer } from './StreamPlayerModal.jsx';
import YouTubeVideoResults from './YouTubeVideoResults.jsx';
import WorkspaceEmptyState from './WorkspaceEmptyState.jsx';
import Button from './ui/Button.jsx';

export default function MovieReviewsDialog({ title, year, onClose }) {
  const [result, setResult] = useState({ candidates: [], nextPageToken: '' });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [video, setVideo] = useState(null);
  const request = useRef(null);

  const search = useCallback(async (pageToken = '') => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const body = { title };
    if (year) body.year = year;
    if (pageToken) body.page_token = pageToken;
    setLoading(true);
    setError('');
    try {
      const page = await fetchJson('/api/youtube/review-search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setResult(previous => {
        const candidates = new Map(previous.candidates.map(candidate => [candidate.video_id, candidate]));
        for (const candidate of page.candidates) candidates.set(candidate.video_id, candidate);
        return {
          candidates: [...candidates.values()],
          nextPageToken: page.next_page_token === pageToken ? '' : page.next_page_token,
        };
      });
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [title, year]);

  useEffect(() => {
    search();
    return () => request.current?.abort();
  }, [search]);

  const movieTitle = [title, year].filter(Boolean).join(' ');
  return <StreamPlayerDialog title={movieTitle} label="Movie Reviews" kicker="Movie Reviews" onClose={onClose}>
    <div className="youtube-movie-source">
      {video ? <>
        <div className="youtube-search-controls">
          <Button type="button" onClick={() => setVideo(null)}>Back to results</Button>
          <strong dir="auto">{video.title}</strong>
        </div>
        <WebStreamPlayer embedUrl={toYouTubeEmbedUrl(video.url)} title={video.title} />
      </> : <>
        <div className="youtube-search-controls">
          <div><strong>YouTube</strong></div>
          {result.nextPageToken && !error && <Button type="button" disabled={loading}
            onClick={() => search(result.nextPageToken)}>Search more</Button>}
        </div>
        {loading && <p className="stream-source-status" role="status"><Loader2 size={18} className="spin" />Searching YouTube…</p>}
        {error && <WorkspaceEmptyState size="compact" role="alert" title={error}
          actions={<Button type="button" onClick={() => search(result.nextPageToken)}>Retry</Button>} />}
        <div className="stream-source-stage">
          {result.candidates.length > 0 && <YouTubeVideoResults videos={result.candidates} disabled={loading} onChoose={setVideo} />}
          {!loading && !error && !result.candidates.length && <WorkspaceEmptyState size="compact"
            title="No playable reviews found" description={result.nextPageToken ? 'Try the next page of results.' : undefined} />}
        </div>
      </>}
    </div>
  </StreamPlayerDialog>;
}
