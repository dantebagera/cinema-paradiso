import { useEffect, useState } from 'react';
import Button from '../../components/ui/Button.jsx';
import WorkspaceEmptyState from '../../components/WorkspaceEmptyState.jsx';
import { StreamPlayerDialog } from '../../components/StreamPlayerModal.jsx';
import IPTVPlayer from './IPTVPlayer.jsx';
import useIPTVPlaybackSession from './useIPTVPlaybackSession.js';
import './iptv.css';

export default function IPTVContinuePlayer({ item, intent, onClose, onChooseSource }) {
  const session = useIPTVPlaybackSession();
  const [failure, setFailure] = useState(null);
  const [attempt, setAttempt] = useState({ intent, revision: 0 });
  const { source, title, episode_label: episode, provider_name: provider } = item;
  const label = [title, episode].filter(Boolean).join(' · ');
  useEffect(() => {
    let active = true;
    setFailure(null);
    session.start(source.provider_id, { ...source, title: label, intent: attempt.intent })
      .catch(error => { if (active) setFailure(error); });
    return () => { active = false; };
  }, [source, label, attempt]);
  const retry = next => setAttempt(current => ({ intent: next, revision: current.revision + 1 }));
  async function close() {
    try { await session.stop(); } finally { onClose(); }
  }
  return <StreamPlayerDialog title={label} kicker={provider} onClose={close}>
    {failure ? <WorkspaceEmptyState title={provider} description={failure.message} role="alert" size="compact">
      <Button onClick={() => retry(attempt.intent)}>Retry</Button>
      {failure.code === 'iptv_seek_unavailable' && <Button onClick={() => retry('restart')}>Start from the beginning</Button>}
      {onChooseSource && <Button onClick={onChooseSource}>Choose another source</Button>}
    </WorkspaceEmptyState> : session.playback ? <IPTVPlayer playback={session.playback} onUnavailable={setFailure} />
      : <WorkspaceEmptyState title="Preparing provider stream…" role="status" size="compact" />}
  </StreamPlayerDialog>;
}
