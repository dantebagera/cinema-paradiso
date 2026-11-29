import { useId, useLayoutEffect, useState } from 'react';
import { ChevronDown, ChevronUp, SlidersHorizontal } from 'lucide-react';
import { formatCount } from '../utils/appUtils.js';
import Button from './ui/Button.jsx';

// Presentation only: opening controls never runs a search or changes selection.
export default function WorkspaceControls({ children, search, filters, selection, actions, headingIcon, regionLabel, defaultExpanded = false, loadedCount = 0, countLabel = 'loaded', selectedCount = 0, summary, notice, label = 'Search, filters & selection', expanded: controlledExpanded, onExpandedChange, autoCollapseKey = '' }) {
  const [localExpanded, setLocalExpanded] = useState(defaultExpanded);
  const [temporaryExpanded, setTemporaryExpanded] = useState(false);
  useLayoutEffect(() => setTemporaryExpanded(false), [autoCollapseKey]);
  // A card temporarily hides controls without overwriting the user's preference.
  // Manual toggles during card viewing last only until that card closes or changes.
  const expanded = autoCollapseKey ? temporaryExpanded : controlledExpanded ?? localExpanded;
  function toggleExpanded() {
    const next = !expanded;
    if (autoCollapseKey) {
      setTemporaryExpanded(next);
      return;
    }
    if (controlledExpanded === undefined) setLocalExpanded(next);
    onExpandedChange?.(next);
  }
  const bodyId = useId();
  return <section className="workspace-controls" aria-label={regionLabel || (label === 'Search, filters & selection' ? 'Search, filters and selection' : label)}>
    <div className="workspace-controls-strip">
      <Button type="button" variant="disclosure" className="workspace-controls-toggle" aria-label={label} aria-expanded={expanded} aria-controls={bodyId} onClick={toggleExpanded}>
        <span className="workspace-controls-heading">
          {headingIcon ?? <SlidersHorizontal size={16}/>}<span>{label}</span>{expanded ? <ChevronUp size={16}/> : <ChevronDown size={16}/>}
        </span>
        <span className="workspace-controls-summary" role="status">
          {loadedCount != null && <span>{formatCount(loadedCount)} {countLabel}</span>}
          {summary && <span title={summary}>{summary}</span>}
          {selectedCount > 0 && <strong>Selected: {formatCount(selectedCount)}</strong>}
        </span>
      </Button>
      {actions && <div className="workspace-controls-actions">{actions}</div>}
    </div>
    {notice && <div className="workspace-controls-notice">{notice}</div>}
    <div id={bodyId} className="workspace-controls-body" hidden={!expanded}>
      {search}
      {filters && <div className="workspace-controls-filters">{filters}</div>}
      {selection}
      {children}
    </div>
  </section>;
}
