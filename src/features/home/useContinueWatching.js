import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchJson } from '../../api/client.js';

const initial = { items: [], hasItems: false, loading: true, errors: [] };

export default function useContinueWatching(active, tvEnabled, streamingEnabled) {
  const [tab, setTab] = useState('all');
  const [feed, setFeed] = useState(initial);
  const pending = useRef(null);
  const current = useRef({ active, tab });
  current.current = { active, tab };

  const cancel = useCallback(() => {
    pending.current?.controller.abort();
    pending.current = null;
  }, []);

  const refresh = useCallback((queue = true) => {
    const { active, tab } = current.current;
    if (!active) return;
    if (pending.current) {
      if (queue) pending.current.queued = true;
      return pending.current.promise;
    }
    const operation = { controller: new AbortController(), queued: false };
    const { signal } = operation.controller;
    pending.current = operation;
    operation.promise = (async () => {
      do {
        operation.queued = false;
        try {
          const result = await fetchJson(`/api/home/continue-watching?tab=${tab}&limit=50`, { signal });
          if (signal.aborted || current.current.tab !== tab) return;
          const errors = [...new Set(Object.values(result.sources || {}).filter(source => source.status === 'error')
            .map(source => `${source.label} history could not be refreshed.`))];
          setFeed({ items: result.items, hasItems: Boolean(result.available_tabs?.all || result.items.length), errors, loading: false });
        } catch (error) {
          if (!signal.aborted && current.current.tab === tab) setFeed(previous => ({ ...previous, loading: false,
            errors: [`Continue Watching could not be refreshed. ${error.message}`] }));
        }
      } while (operation.queued && !signal.aborted && current.current.active && current.current.tab === tab);
    })().finally(() => {
      if (pending.current === operation) pending.current = null;
    });
    return operation.promise;
  }, []);

  const selectTab = useCallback(next => {
    if (next === tab) return;
    cancel();
    setFeed(previous => ({ ...previous, items: [], loading: true }));
    setTab(next);
  }, [tab, cancel]);

  const gates = useRef([tvEnabled, streamingEnabled]);
  useEffect(() => {
    const reset = () => {
      cancel();
      setFeed(initial);
      refresh();
    };
    window.addEventListener('cp-data-root-changed', reset);
    const changed = gates.current[0] !== tvEnabled || gates.current[1] !== streamingEnabled;
    gates.current = [tvEnabled, streamingEnabled];
    if (changed) reset();
    else if (active) refresh(false);
    else if (tab !== 'all') {
      cancel();
      setTab('all');
      setFeed(initial);
    }
    const events = ['cp-continue-watching-changed', 'cp-iptv-catalog-changed'];
    if (active) events.forEach(event => window.addEventListener(event, refresh));
    const timer = active ? window.setInterval(() => refresh(false), 15000) : null;
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('cp-data-root-changed', reset);
      events.forEach(event => window.removeEventListener(event, refresh));
    };
  }, [active, tab, refresh, cancel, tvEnabled, streamingEnabled]);
  useEffect(() => cancel, [cancel]);
  return { ...feed, tab, selectTab, refresh };
}
