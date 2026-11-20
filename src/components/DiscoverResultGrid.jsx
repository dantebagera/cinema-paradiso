import WorkspaceEmptyState from './WorkspaceEmptyState.jsx';
import { cx } from '../utils/appUtils.js';

export function CatalogLoadingGrid({ className = 'discover-grid', gridRef, label }) {
  return <>
    {label && <p role="status">{label}</p>}
    <div ref={gridRef} className={className} aria-hidden="true">
      <div className="movie-card skeleton-card" />
      <div className="movie-card skeleton-card" />
      <div className="movie-card skeleton-card" />
    </div>
  </>;
}

export default function DiscoverResultGrid({ error, loading, emptyText, emptyHint, className, gridRef, children }) {
  const items = Array.isArray(children) ? children.filter(Boolean) : children ? [children] : [];
  if (loading) {
    return <CatalogLoadingGrid gridRef={gridRef} className={cx('discover-grid', className)} />;
  }
  if (error) return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>Could not load this view.</strong><span>{error}</span></WorkspaceEmptyState>;
  if (!items.length) return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>{emptyText}</strong><span>{emptyHint || 'Check Settings if this depends on TMDB, Prowlarr, or Ollama.'}</span></WorkspaceEmptyState>;
  return <div ref={gridRef} className={cx('discover-grid', className)}>{items}</div>;
}
