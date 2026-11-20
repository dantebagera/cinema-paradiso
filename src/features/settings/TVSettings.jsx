import Button from '../../components/ui/Button.jsx';
import SettingsPanel from '../../components/ui/SettingsPanel.jsx';
import { Tv } from 'lucide-react';
import FormField, { Textarea } from '../../components/ui/FormField.jsx';
import { useEffect, useState } from 'react';
import { fetchJson } from '../../api/client.js';

export default function TVSettings({ notify }) {
  const [enabled, setEnabled] = useState(false);
  const [roots, setRoots] = useState('');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let alive = true;
    fetchJson('/api/tv/config').then((data) => {
      if (alive) { setEnabled(Boolean(data.enabled)); setRoots((data.roots || []).join('\n')); setBusy(false); }
    }).catch((failure) => { if (alive) { setError(failure.message); setBusy(false); } });
    return () => { alive = false; };
  }, []);

  async function save() {
    setBusy(true);
    try {
      const data = await fetchJson('/api/tv/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled, roots: roots.split(/\r?\n/).map((value) => value.trim()).filter(Boolean) }),
      });
      setEnabled(Boolean(data.enabled));
      setRoots((data.roots || []).join('\n'));
      setError('');
      window.dispatchEvent(new CustomEvent('cp-tv-capability-changed', { detail: data.enabled }));
      notify?.('TV settings saved');
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  return <SettingsPanel id="settings-tv" className="integration-gold" icon={Tv} title="Native TV library" label="Library"
    text="Keep series, episodes, files, and progress in the separate TV catalog."
    feedback={error ? <p role="alert">{error}</p> : null}>
    <label className="settings-checkbox-field"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} /><span><strong>Enable native TV</strong><small>Shows TV in Library, Discover, Home, and Downloads.</small></span></label>
    <FormField ><span>TV library roots</span><Textarea rows="3" value={roots} onChange={(event) => setRoots(event.target.value)} placeholder="One existing folder per line" /><small>Local and Plex-discovered files must stay inside these folders.</small></FormField>
    <Button variant="primary" type="button"  disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save TV settings'}</Button>
  </SettingsPanel>;
}
