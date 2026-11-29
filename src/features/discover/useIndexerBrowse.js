import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson } from '../../api/client.js';
import { resolutionRank } from '../../utils/libraryUtils.js';
import { filterEnrichedIndexerResults } from '../../discoverUtils.js';

const FRESH_MS = 5 * 60_000;
const EMPTY_ROWS = [];
const initial = { source: 'all', query: '', started: false, loading: false, error: '', shown: null, pending: null };

function groupKey(row) {
  return JSON.stringify([(row.parsed_title || row.title || '').trim().toLowerCase(), String(row.parsed_year || row.year || '')]);
}

function orderRows(rows, resolution, sort) {
  return rows.filter(row => resolution === 'all' || row.variants.some(v => (v.resolution || 'Unknown') === resolution))
    .sort((a, b) => {
      if (sort === 'posted-desc') return (b.posted_at || '').localeCompare(a.posted_at || '') || b.best_seeders - a.best_seeders;
      if (sort === 'year-desc') return Number(b.year || 0) - Number(a.year || 0);
      if (sort === 'title-asc') return a.title.localeCompare(b.title);
      if (sort === 'quality-desc') return resolutionRank(b.best_resolution) - resolutionRank(a.best_resolution) || b.best_seeders - a.best_seeders;
      return b.best_seeders - a.best_seeders;
    });
}

export function useIndexerBrowse({ sort, resolution, onOwnership, onScopeChange, indexers, onIndexers }) {
  const [view, setView] = useState(initial);
  const request = useRef(null);
  const details = useRef(new Map());
  const [revision, setRevision] = useState(0);
  const gridRef = useRef(null);
  const orderRef = useRef([]);
  const ownership = useRef(onOwnership);
  ownership.current = onOwnership;
  const raw = view.shown?.results || EMPTY_ROWS;
  function withDetails(releases) {
    return filterEnrichedIndexerResults(releases.map(row => ({
      ...row, metadata: row.metadata?.tmdb_id ? row.metadata : details.current.get(groupKey(row))?.metadata || row.metadata
    })));
  }
  const rows = useMemo(() => withDetails(raw), [raw, revision]);
  const filtered = useMemo(() => orderRows(rows, resolution, sort), [rows, resolution, sort]);
  orderRef.current = filtered;
  useEffect(() => () => request.current?.abort(), []);

  // Raw cards render immediately. Enrich the cards actually in view first,
  // then the remaining filtered results. A new selection cancels this work.
  useEffect(() => {
    if (!raw.length) return;
    const controller = new AbortController();
    const { signal } = controller;
    const waiting = new Map();
    for (const row of orderRef.current) {
      const key = groupKey(row);
      if (!row.metadata?.tmdb_id && !(details.current.get(key)?.retryAt > Date.now())) waiting.set(key, row);
    }
    async function enrich() {
      ownership.current(orderRef.current);
      while (waiting.size && !signal.aborted) {
        const visible = [];
        const cards = gridRef.current?.children || [];
        for (let i = 0; i < cards.length; i++) {
          const box = cards[i].getBoundingClientRect();
          if (box.top >= window.innerHeight) break;
          if (box.bottom > 0 && orderRef.current[i]) visible.push(groupKey(orderRef.current[i]));
        }
        const batch = [...new Set([...visible.filter(key => waiting.has(key)), ...waiting.keys()])].slice(0, 8);
        await Promise.all(batch.map(async key => {
          const row = waiting.get(key);
          waiting.delete(key);
          const params = new URLSearchParams({ title: row.parsed_title || row.title });
          if (row.parsed_year) params.set('year', row.parsed_year);
          try {
            const metadata = await fetchJson(`/api/metadata?${params}`, { signal });
            if (!signal.aborted && Object.keys(metadata).length) {
              details.current.set(key, { metadata, retryAt: Date.now() + FRESH_MS });
              if (details.current.size > 600) details.current.delete(details.current.keys().next().value);
            }
          } catch { /* The release remains browsable without a TMDB match. */ }
        }));
        if (!signal.aborted) setRevision(n => n + 1);
      }
      if (!signal.aborted) ownership.current(withDetails(raw));
    }
    enrich();
    return () => controller.abort();
  }, [raw, resolution, sort]);

  function reset() {
    request.current?.abort();
    setView(initial);
    onScopeChange();
  }

  async function loadBrowse({ source = view.source, query = '', force = false } = {}) {
    query = query.trim();
    const same = view.started && view.source === source && view.query === query;
    if (same && view.loading) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    let previous = same && !query ? view.shown : null;
    // A changed directory can reuse a numeric ID for a different source.
    const directoryMatches = snapshot => !snapshot?.indexers || !indexers ||
      JSON.stringify(snapshot.indexers) === JSON.stringify(indexers);
    if (!directoryMatches(previous)) previous = null;
    const pending = previous ? view.pending : null;
    if (!previous) onScopeChange();
    setView({ ...initial, source, query, started: true, shown: previous, loading: true,
      pending });
    const params = new URLSearchParams();
    if (source !== 'all') params.set('indexer_id', source);
    try {
      if (!query && !previous) {
        // The snapshot is local to CP. A cache miss never prevents a provider read.
        const cached = await fetchJson(`/api/explore/indexer-snapshot?${params}`, { signal }).catch(() => null);
        if (signal.aborted) return;
        previous = directoryMatches(cached?.snapshot) ? cached?.snapshot : null;
        if (previous) setView(current => ({ ...current, shown: previous }));
      }
      const lastCheck = pending?.checked_at || previous?.checked_at;
      if (previous && !force && Date.now() - lastCheck < FRESH_MS) {
        setView(current => ({ ...current, loading: false }));
        return;
      }
      if (query) params.set('q', query);
      else params.set('latest', '1');
      const data = await fetchJson(`/api/explore/browse?${params}`, { signal });
      if (signal.aborted) return;
      if (data.indexers?.length) onIndexers(data.indexers);
      const next = { results: data.results || [], checked_at: data.checked_at || Date.now(), indexers: data.indexers };
      if (previous && JSON.stringify(previous.results) !== JSON.stringify(next.results)) {
        setView(current => ({ ...current, pending: next, loading: false }));
      } else {
        setView(current => ({ ...current, shown: previous ? { ...previous, checked_at: next.checked_at } : next,
          pending: null, loading: false }));
      }
    } catch (error) {
      if (!signal.aborted) setView(current => ({ ...current, error: error.message, loading: false }));
    }
  }

  function reveal() {
    if (!view.pending) return;
    request.current?.abort();
    onScopeChange();
    setView(current => ({ ...current, shown: current.pending, pending: null, loading: false }));
  }
  const newCount = useMemo(() => {
    const existing = new Set(raw.map(groupKey));
    return view.pending?.results.filter(row => !existing.has(groupKey(row))).length || 0;
  }, [raw, view.pending]);
  return { view, rows, filtered, gridRef, loadBrowse, reset, reveal, newCount };
}
