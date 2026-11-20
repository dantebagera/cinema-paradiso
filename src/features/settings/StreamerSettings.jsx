import { useState } from 'react';
import { Plus } from 'lucide-react';
import { fetchJson } from '../../api/client.js';
import { searchTmdbMetadata } from '../../api/metadata.js';
import Badge from '../../components/ui/Badge.jsx';
import Button, { ActionLink } from '../../components/ui/Button.jsx';
import { DialogActions } from '../../components/ui/DialogShell.jsx';
import FormField, { Input, Select } from '../../components/ui/FormField.jsx';
import SettingsPanel from '../../components/ui/SettingsPanel.jsx';
import { StreamPlayerDialog, WebStreamPlayer } from '../../components/StreamPlayerModal.jsx';

const playbackLabels = { embed: 'Plays in CP', browser: 'Opens in browser' };

function titleLabel(title) {
  return [title.title || title.name, title.year || title.first_air_date?.slice(0, 4)].filter(Boolean).join(' · ');
}

function StreamerTarget({ label, media, target, onChange, disabled }) {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [status, setStatus] = useState('');
  const [searching, setSearching] = useState(false);
  const tv = media === 'tv';
  const prefix = label === 'example title' ? 'Example' : 'Second';

  async function search() {
    if (!query.trim() || searching) return;
    setSearching(true);
    setStatus('');
    setResults([]);
    try {
      const response = tv
        ? await fetchJson(`/api/tv/discover?query=${encodeURIComponent(query.trim())}`)
        : await searchTmdbMetadata({ title: query });
      const rows = (tv ? response.items : response.results) || [];
      setResults(rows);
      if (!rows.length) setStatus('No matching titles.');
    } catch (failure) {
      setStatus(failure.message);
    } finally {
      setSearching(false);
    }
  }

  return <div className="settings-field-stack">
    <FormField>
      <span>Search {label}</span>
      <Input value={query} onChange={event => {
        setQuery(event.target.value);
        setResults([]);
        setStatus('');
        onChange({});
      }} disabled={disabled || searching} />
    </FormField>
    <div className="settings-action-grid">
      <Button type="button" loading={searching} disabled={disabled || searching || !query.trim()} onClick={search}>
        Find {label}
      </Button>
    </div>
    {status && <small role="status">{status}</small>}
    {results.length > 0 && <FormField>
      <span>Select {label}</span>
      <Select value={target.tmdb_id || ''} disabled={disabled}
        onChange={event => onChange(results.find(row => String(row.tmdb_id) === event.target.value) || {})}>
        <option value="">Choose a title</option>
        {results.map(row => <option key={row.tmdb_id} value={row.tmdb_id}>{titleLabel(row)}</option>)}
      </Select>
    </FormField>}
    {tv && target.tmdb_id && <div className="settings-action-grid">
      <FormField><span>{prefix} season</span><Input type="number" min="0" step="1" value={target.season_number ?? ''}
        disabled={disabled} onChange={event => onChange({ ...target, season_number: event.target.value })} /></FormField>
      <FormField><span>{prefix} episode</span><Input type="number" min="1" step="1" value={target.episode_number ?? ''}
        disabled={disabled} onChange={event => onChange({ ...target, episode_number: event.target.value })} /></FormField>
    </div>}
  </div>;
}

async function targetIdentity(target, lookupImdb) {
  const { tmdb_id, season_number, episode_number } = target;
  let imdb_id = target.imdb_id;
  if (tmdb_id && lookupImdb && !imdb_id) {
    const data = await fetchJson(`/api/tmdb/imdb_id?tmdb_id=${encodeURIComponent(tmdb_id)}`);
    imdb_id = data.imdb_id;
  }
  return { tmdb_id, imdb_id, season_number, episode_number };
}

function postJson(path, data) {
  return fetchJson(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data)
  });
}

function StreamerEditor({ streamer, onCancel, onSaved, onPending }) {
  const initialMedia = streamer?.last_media || 'movie';
  const [draft, setDraft] = useState({
    url: streamer?.url || '', media: initialMedia, example_url: '', check_url: '',
    manual_template: streamer?.[initialMedia]?.template || '',
    example: {}, check: {}
  });
  const [review, setReview] = useState(null);
  const [preview, setPreview] = useState(false);
  const [browserOpened, setBrowserOpened] = useState(false);
  const [mode, setMode] = useState('');
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const busy = Boolean(pending);

  function edit(changes) {
    setDraft(current => ({ ...current, ...changes }));
    setReview(null);
    setBrowserOpened(false);
    setMode('');
    setError('');
  }

  async function analyze() {
    setPending('analyze');
    setReview(null);
    setBrowserOpened(false);
    setMode('');
    setError('');
    try {
      const lookupImdb = draft.media === 'movie' && /tt\d{7,12}|\{imdb_id\}/i.test(
        [draft.url, draft.example_url, draft.check_url, draft.manual_template].join(' ')
      );
      const [example, check] = await Promise.all([targetIdentity(draft.example, lookupImdb), targetIdentity(draft.check, lookupImdb)]);
      const payload = { ...draft, example, check };
      const result = await postJson('/api/streaming/analyze', payload);
      setReview({ result, payload });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending('');
    }
  }

  async function save(playback = '') {
    setPending('save');
    onPending(true);
    setError('');
    try {
      const payload = playback ? review.payload : { url: draft.url, media: draft.media };
      const saved = await postJson('/api/streaming/streamers', { ...payload, playback });
      onSaved(saved);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending('');
      onPending(false);
    }
  }

  const previewUrl = review?.result.preview_url;
  const tv = draft.media === 'tv';
  const code = tv ? ` · S${String(draft.check.season_number).padStart(2, '0')}E${String(draft.check.episode_number).padStart(2, '0')}` : '';
  const previewTitle = `${draft.check.title || draft.check.name || ''}${code}`;
  const label = tv ? 'series or episode' : 'movie';
  const canSave = Boolean(draft.url.trim()) && !busy;

  return <div className="settings-field-stack">
    <FormField>
      <span>Streamer URL</span>
      <Input type="url" aria-label="Streamer URL" value={draft.url} disabled={busy || Boolean(streamer)}
        placeholder="https://example.com" onChange={event => edit({ url: event.target.value })} />
      <small>Paste a homepage or a working {label} link.</small>
    </FormField>
    <FormField><span>Content type</span>
      <Select value={draft.media} disabled={busy} onChange={event => {
        const media = event.target.value;
        edit({ media, example: {}, check: {}, example_url: '', check_url: '',
          manual_template: streamer?.[media]?.template || '' });
      }}>
        <option value="movie">Movies</option>
        <option value="tv">TV episodes</option>
      </Select>
    </FormField>
    <FormField><span>Example link</span>
      <Input type="url" aria-label="Example link" value={draft.example_url} disabled={busy}
        onChange={event => edit({ example_url: event.target.value })} />
      <small>Use this if the streamer URL is a homepage and CP needs a working example.</small>
    </FormField>
    <StreamerTarget key={`${draft.media}-example`} label="example title" media={draft.media}
      target={draft.example} onChange={example => edit({ example })} disabled={busy} />
    <StreamerTarget key={`${draft.media}-check`} label="second title" media={draft.media}
      target={draft.check} onChange={check => edit({ check })} disabled={busy} />
    <FormField><span>Second example link</span>
      <Input type="url" aria-label="Second example link" value={draft.check_url} disabled={busy}
        onChange={event => edit({ check_url: event.target.value })} />
      <small>Optional. Use a working link when several formats fit.</small>
    </FormField>
    <SettingsPanel title="Advanced">
      <FormField><span>Manual URL template</span>
        <Input aria-label="Manual URL template" value={draft.manual_template} disabled={busy}
          onChange={event => edit({ manual_template: event.target.value })} />
        <small>{tv ? 'Use {tmdb_id}, {season_number}, and {episode_number}.' : 'Use {tmdb_id} or {imdb_id}.'}</small>
      </FormField>
    </SettingsPanel>
    {error && <p role="alert">{error}</p>}
    {review && <p role="status">{review.result.message}</p>}
    {mode && <p role="status">Playback confirmed for {previewTitle}. {playbackLabels[mode]}.</p>}
    <div className="settings-action-grid">
      <Button type="button" disabled={!canSave} loading={pending === 'analyze'} onClick={analyze}>Analyze streamer</Button>
      {previewUrl && <>
        <Button type="button" disabled={busy} onClick={() => setPreview(true)}>Preview in CP</Button>
        {busy ? null : <ActionLink href={previewUrl} target="_blank" rel="noopener noreferrer"
          onClick={() => setBrowserOpened(true)}>Preview in browser</ActionLink>}
        {browserOpened && <Button type="button" disabled={busy} onClick={() => setMode('browser')}>Confirm browser playback</Button>}
      </>}
      {review?.result.preview_url && <Button type="button" variant="primary" disabled={busy || !mode}
        loading={pending === 'save'} onClick={() => save(mode)}>Save streamer</Button>}
      {!mode && <Button type="button" disabled={!canSave} loading={pending === 'save'} onClick={() => save()}>
        {streamer?.[draft.media] ? 'Disable and save' : 'Save unverified'}
      </Button>}
      <Button type="button" disabled={busy} onClick={onCancel}>Cancel</Button>
    </div>
    {preview && <StreamPlayerDialog title={previewTitle} label="Preview" kicker="Streamer test" onClose={() => setPreview(false)}>
      <WebStreamPlayer embedUrl={previewUrl} title={previewTitle} sandboxed />
      <DialogActions>
        <p>Confirm after the correct {tv ? 'episode' : 'movie'} starts playing.</p>
        <Button type="button" variant="primary" onClick={() => {
          setMode('embed');
          setPreview(false);
        }}>Confirm playback in CP</Button>
      </DialogActions>
    </StreamPlayerDialog>}
  </div>;
}

export default function StreamerSettings({ streamers, onSaved, onPending, disabled, tvStreamerId, onTvStreamerChange }) {
  const [editor, setEditor] = useState(null);
  const tvStreamers = streamers.filter(streamer => streamer.tv);

  return <div className="settings-field-stack">
    {streamers.map(streamer => <div key={streamer.id} className="settings-action-grid">
      <strong>{streamer.label}</strong>
      {streamer.legacy ? <Badge kind="status">Existing custom URL</Badge> : <>
        <Badge kind="status" tone={streamer.movie ? 'owned' : 'neutral'}>
          Movies: {playbackLabels[streamer.movie?.mode] || 'Unverified'}
        </Badge>
        <Badge kind="status" tone={streamer.tv ? 'owned' : 'neutral'}>
          TV: {playbackLabels[streamer.tv?.mode] || 'Unverified'}
        </Badge>
        <Button type="button" size="compact" disabled={disabled || Boolean(editor)}
          aria-label={`Edit ${streamer.label}`} onClick={() => setEditor({ streamer })}>Edit</Button>
      </>}
    </div>)}
    {tvStreamers.length > 0 && <FormField>
      <span>TV episode streamer</span>
      <Select value={tvStreamerId} disabled={disabled || Boolean(editor)} onChange={event => onTvStreamerChange(event.target.value)}>
        <option value="">Use streaming provider above</option>
        {tvStreamers.map(streamer => <option key={streamer.id} value={streamer.id}>{streamer.label}</option>)}
      </Select>
    </FormField>}
    {editor ? <StreamerEditor streamer={editor.streamer} onPending={onPending} onCancel={() => setEditor(null)}
      onSaved={saved => { onSaved(saved); setEditor(null); }} />
      : <div className="settings-action-grid">
        <Button type="button" icon={Plus} disabled={disabled} onClick={() => setEditor({})}>Add Streamer</Button>
      </div>}
  </div>;
}
