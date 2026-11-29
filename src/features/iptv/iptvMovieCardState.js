// Provider identities stay here; CP curation receives only accepted film identities.
export function mergeMovieCardDetails(movie, detail) {
  const matches = detail && movieCardIdentity(movie) === movieCardIdentity(detail);
  return detail && matches ? { ...movie, ...detail } : movie;
}

export function movieCardIdentity(movie) {
  return JSON.stringify([movie?.movie_key || movie?.item_id, Boolean(movie?.matched), acceptedMovie(movie)?.tmdb_id || '']);
}

export function acceptedMovie(movie) {
  if (!movie?.matched || !Number(movie.tmdb_id) || ['sports', 'music'].includes(movie.category)) return null;
  return { ...movie, movie_key: `tmdb:${movie.tmdb_id}`, tmdb_id: String(movie.tmdb_id),
    title: movie.title || movie.name, poster_url: movie.image_url || movie.poster_url || '' };
}

export function verifiedLibraryCopy(movie, result) {
  const identity = acceptedMovie(movie);
  const canonical = result?.canonical_card?.canonical_metadata;
  return identity && result?.found && result.playable === true && String(result.path || '').trim()
    && canonical?.accepted && String(canonical.tmdb_id) === identity.tmdb_id ? result : null;
}

export function movieSelectionKey(providerId, movie) {
  return `${providerId}:${acceptedMovie(movie)?.movie_key || `source:${movie.item_id}`}`;
}

export async function resolveMovieChoices(movie, { library, sources }) {
  const identity = acceptedMovie(movie);
  const [local, provider] = await Promise.allSettled([
    identity ? library(identity) : Promise.resolve([]), sources(movie)
  ]);
  const choices = [], errors = [];
  if (local.status === 'rejected') errors.push(`Library: ${local.reason.message}`);
  else {
    const copy = local.value.find(result => verifiedLibraryCopy(movie, result));
    if (copy) choices.push({ type: 'library', id: `library:${copy.path}`, path: copy.path, owned: copy });
  }
  if (provider.status === 'rejected') errors.push(`Provider: ${provider.reason.message}`);
  else {
    const exact = !String(movie.movie_key || '').startsWith('tmdb:');
    const seen = new Set();
    for (const source of provider.value) {
      if (!source.available || !source.item_id || (exact && String(source.item_id) !== String(movie.item_id))) continue;
      if (seen.has(String(source.item_id))) continue;
      seen.add(String(source.item_id));
      choices.push({ type: 'iptv', id: `iptv:${source.item_id}`, source });
    }
  }
  return { choices, errors };
}
