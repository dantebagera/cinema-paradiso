export const IPTV_AUTO_SYNC_MAX_AGE_MS = 24 * 60 * 60 * 1000;
const pendingSyncs = new Map();

export function shouldAutoSyncIPTVCatalog(status, now = Date.now(), maxAgeMs = IPTV_AUTO_SYNC_MAX_AGE_MS) {
  if (!status?.configured || status?.sync?.state === 'running') return false;

  const lastSyncSeconds = Number(status.last_sync || 0);
  if (!Number.isFinite(lastSyncSeconds) || lastSyncSeconds <= 0) return true;

  return now - (lastSyncSeconds * 1000) >= maxAgeMs;
}

export function refreshDueIPTVCatalog(api, status) {
  if (!status?.provider_id || !shouldAutoSyncIPTVCatalog(status)) return null;
  const id = status.provider_id;
  if (!pendingSyncs.has(id)) {
    pendingSyncs.set(id, api.sync(id).finally(() => pendingSyncs.delete(id)));
  }
  return pendingSyncs.get(id);
}
