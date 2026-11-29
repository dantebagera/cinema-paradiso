import { createContext, useEffect, useMemo, useRef, useState } from 'react';
import { CATALOG_GENERATION_CHANGED_EVENT, fetchOwnershipChecks } from '../../api/library.js';
import { announceCurationChanged, fetchCurationJson, fetchUserListsCached } from '../../api/curation.js';
import { discoverMoviePayload, listsForDiscoverMovie } from '../../discoverUtils.js';
import { iptvApi } from '../../api/iptv.js';
import { acceptedMovie, verifiedLibraryCopy, movieSelectionKey, resolveMovieChoices } from './iptvMovieCardState.js';

export const IPTVMovieCardContext = createContext(null);

export default function useIPTVMovieCards({ providerId, movies, scope, active, onPlayLocal, onPlaySource, notify }) {
  const [ownership, setOwnership] = useState({});
  const [userLists, setUserLists] = useState([]);
  const [selection, setSelection] = useState(new Map());
  const [chooser, setChooser] = useState(null);
  const [revision, setRevision] = useState(0);
  const epoch = useRef(0), launching = useRef(null), currentScope = useRef(scope);
  // Invalidate during render too: a response must not win between render and effects.
  if (currentScope.current !== scope) { currentScope.current = scope; epoch.current++; }
  const accepted = useMemo(() => [...new Map(movies.map(acceptedMovie).filter(Boolean).map(movie => [movie.tmdb_id, movie])).values()], [movies]);
  const ids = accepted.map(movie => movie.tmdb_id).sort().join(',');
  useEffect(() => {
    let cancelled = false;
    setOwnership({});
    if (!active || !accepted.length) return;
    fetchOwnershipChecks(accepted, { fresh: revision > 0 }).then(results => {
      if (!cancelled) setOwnership(Object.fromEntries(accepted.map(movie => [movie.tmdb_id,
        results.find(result => verifiedLibraryCopy(movie, result)) || null])));
    }).catch(() => { /* Playback surfaces retry; raw provider cards remain usable. */ });
    return () => { cancelled = true; };
  }, [providerId, ids, revision, active]);
  useEffect(() => {
    const refresh = () => { epoch.current++; setChooser(null); setRevision(value => value + 1); };
    window.addEventListener('cp-library-changed', refresh);
    window.addEventListener(CATALOG_GENERATION_CHANGED_EVENT, refresh);
    return () => { window.removeEventListener('cp-library-changed', refresh); window.removeEventListener(CATALOG_GENERATION_CHANGED_EVENT, refresh); };
  }, []);
  useEffect(() => {
    let cancelled = false;
    const load = () => fetchUserListsCached().then(data => { if (!cancelled) setUserLists(data.lists || []); }).catch(error => notify?.(error.message, 'error'));
    if (active) load();
    window.addEventListener('cp-curation-changed', load);
    return () => { cancelled = true; window.removeEventListener('cp-curation-changed', load); };
  }, [active]);
  useEffect(() => { epoch.current++; setChooser(null); }, [scope, active]);
  useEffect(() => { setSelection(new Map()); }, [providerId]);
  useEffect(() => {
    setSelection(current => {
      const next = new Map(current);
      for (const [key, selected] of current) {
        const visible = movies.find(movie => movie.movie_key === selected.movie_key || String(movie.item_id) === String(selected.item_id));
        if (visible && movieSelectionKey(providerId, visible) !== key) next.delete(key);
      }
      return next.size === current.size ? current : next;
    });
  }, [movies, providerId]);
  useEffect(() => () => { epoch.current++; }, []);

  const ownedFor = movie => verifiedLibraryCopy(movie, ownership[String(movie.tmdb_id)]);
  function listsFor(movie) {
    const identity = acceptedMovie(movie);
    return identity ? listsForDiscoverMovie(identity, userLists, ownedFor(movie)) : [];
  }
  const curationBusy = useRef(new Set());
  async function toggleSystem(movie, systemType) {
    const identity = acceptedMovie(movie), owned = ownedFor(movie);
    if (!identity || (systemType === 'watched' && !owned)) return;
    const key = `${identity.tmdb_id}:${systemType}`;
    if (curationBusy.current.has(key)) return;
    curationBusy.current.add(key);
    try {
      await fetchCurationJson(`/api/user/system-lists/${systemType}/toggle`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ movie: discoverMoviePayload(identity, owned),
          active: !listsFor(movie).some(list => list.system_type === systemType || list.id === systemType) })
      });
      announceCurationChanged();
    } catch (error) { notify?.(error.message, 'error'); }
    finally { curationBusy.current.delete(key); }
  }
  function toggleSelection(movie, checked) {
    const key = movieSelectionKey(providerId, movie);
    setSelection(current => { const next = new Map(current); if (checked) next.set(key, movie); else next.delete(key); return next; });
  }
  function closeChooser() { epoch.current++; setChooser(null); }
  async function choose(choice, snapshot = chooser) {
    if (!snapshot || snapshot.epoch !== epoch.current || launching.current === snapshot.epoch) return;
    launching.current = snapshot.epoch;
    setChooser(current => current ? { ...current, launching: true } : current);
    try {
      if (choice.type === 'library') {
        // Revalidate immediately before dispatch, including disappearance since opening.
        const fresh = await fetchOwnershipChecks([acceptedMovie(snapshot.movie)], { fresh: true });
        const copy = fresh.find(result => verifiedLibraryCopy(snapshot.movie, result) && result.path === choice.path);
        if (snapshot.epoch !== epoch.current) return;
        if (!copy) throw new Error('Library copy is no longer playable. Retry source lookup.');
        const result = await onPlayLocal(copy.path);
        if (result === null) throw new Error('Library player could not start. Retry or choose a provider source.');
      } else {
        if (snapshot.epoch !== epoch.current) return;
        await onPlaySource(snapshot.providerId, snapshot.movie, choice.source);
      }
      if (snapshot.epoch === epoch.current) closeChooser();
    } catch (error) {
      if (snapshot.epoch === epoch.current) setChooser({ ...snapshot, loading: false, launching: false, errors: [error.message] });
    } finally { if (launching.current === snapshot.epoch) launching.current = null; }
  }
  async function play(movie) {
    if (launching.current === epoch.current || chooser?.loading) return;
    const request = ++epoch.current;
    const snapshot = { movie, providerId, epoch: request, loading: true, choices: [], errors: [] };
    setChooser(snapshot);
    const result = await resolveMovieChoices(movie, {
      library: identity => fetchOwnershipChecks([identity], { fresh: true }),
      sources: async item => item.movie_key
        ? (await iptvApi.movieSources(providerId, item.movie_key)).items || []
        : [{ ...item, available: item.available !== false }]
    });
    if (request !== epoch.current) return;
    const resolved = { ...snapshot, ...result, loading: false };
    setChooser(resolved);
    if (!result.errors.length && result.choices.length === 1) await choose(result.choices[0], resolved);
  }
  return { ownership, ownedFor, listsFor, toggleSystem, selection, setSelection, toggleSelection,
    chooser, play, choose, closeChooser, retry: () => { const movie = chooser?.movie; closeChooser(); if (movie) play(movie); } };
}
