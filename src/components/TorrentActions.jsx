import { ActionLink } from './ui/Button.jsx';
import Button from './ui/Button.jsx';
import { Download, ExternalLink, Loader2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { fetchJson } from '../api/client.js';
import { loadTorrentHandlingConfig } from '../api/qbittorrent.js';
import { cx, torrentPrimaryAction } from '../utils/appUtils.js';

export default function TorrentActions({ variant, movieTitle, movieYear, tmdbId = '', imdbId = '', upgrade = false, notify, primary = false, onSubmitted }) {
  const action = torrentPrimaryAction(variant);
  const magnetUrl = String(variant?.magnet_url || '').trim().toLowerCase().startsWith('magnet:')
    ? String(variant.magnet_url).trim()
    : '';
  const downloadUrl = /^https?:\/\//i.test(String(variant?.download_url || '').trim())
    ? String(variant.download_url).trim()
    : '';
  const hasStableIdentity = Boolean(tmdbId || imdbId);
  const [mode, setMode] = useState('embedded');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    loadTorrentHandlingConfig().then((config) => { if (!cancelled) setMode(config.mode || 'embedded'); }).catch(() => {});
    return () => { cancelled = true; };
  }, []);

  async function handlePrimary() {
    if (action.kind === 'none' || action.kind === 'source') return;
    setBusy(true);
    try {
      const config = await loadTorrentHandlingConfig();
      setMode(config.mode || 'embedded');
      if (config.mode === 'system') {
        if (!magnetUrl) {
          notify('This result has no magnet link. Use Open source page instead.', 'error');
          return;
        }
        window.location.href = magnetUrl;
        return;
      }
      const job = await fetchJson('/api/qbittorrent/submit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          magnet_url: magnetUrl,
          download_url: downloadUrl,
          title: movieTitle || '',
          year: movieYear || '',
          tmdb_id: tmdbId || '',
          imdb_id: imdbId || '',
          upgrade: Boolean(upgrade),
          release_title: variant.title || '',
          indexer: variant.indexer || '',
          expected_size: Number(variant.size_bytes || variant.size || 0),
          info_hash: variant.info_hash || variant.infoHash || ''
        })
      });
      if (job.already_exists) {
        const status = job.state === 'imported'
          ? 'already imported'
          : job.state === 'validating'
            ? 'is already validating'
            : 'already added';
        notify(`${variant.title || movieTitle} ${status}`);
      } else {
        notify(`${variant.title || movieTitle} ${job.state === 'validating' ? 'is validating before download' : 'download added'}`);
      }
      onSubmitted?.();
    } catch (error) {
      notify(`qBittorrent submission failed: ${error.message}`, 'error');
    } finally {
      setBusy(false);
    }
  }

  const canSubmit = (action.kind === 'magnet' || (action.kind === 'torrent' && mode === 'embedded'))
    && (mode === 'system' || hasStableIdentity);
  return <div className="torrent-action-group">
    {canSubmit ? <Button variant={primary ? 'primary' : 'secondary'} type="button"  onClick={handlePrimary} disabled={busy}>{busy ? <Loader2 size={15} className="spin" /> : <Download size={15} />}{mode === 'system' ? 'Open magnet' : 'Download'}</Button> : action.kind === 'torrent' ? <span className="torrent-no-link">No magnet</span> : null}
    {mode === 'embedded' && magnetUrl ? <ActionLink  href={magnetUrl}><ExternalLink size={15} /> Open externally</ActionLink> : null}
    {variant.info_url ? <ActionLink  href={variant.info_url} target="_blank" rel="noreferrer"><ExternalLink size={15} /> Open source page</ActionLink> : null}
    {action.kind === 'none' ? <span className="torrent-no-link">No link</span> : null}
  </div>;
}
