import { useState } from 'react';
import { LayoutGrid } from 'lucide-react';
import WorkspaceControls from '../WorkspaceControls.jsx';
import Button from './Button.jsx';

function ChoiceIcon({ option }) {
  const [failedUrl, setFailedUrl] = useState(null);
  const Icon = option?.icon || LayoutGrid;
  const name = option?.name || '';
  const words = name.replace(/([a-z])([A-Z])/g, '$1 $2').split(/[\s._-]+/);
  const initials = words.length > 1 ? words.slice(0, 2).map(word => word[0]).join('') : name.slice(0, 2);
  let artwork = <Icon size={17}/>;
  if (option && !option.icon) artwork = initials.toUpperCase();
  if (option?.logo && option.logo !== failedUrl) {
    artwork = <img src={option.logo} alt="" onError={() => setFailedUrl(option.logo)}/>;
  }
  return <span className="cp-choice-icon" aria-hidden="true">{artwork}</span>;
}

// Presentation only. The caller owns the options, current choice and request.
export default function IconChoicePicker({ label, groupLabel, prompt, options, selectedId, onChoose, expanded, onExpandedChange, children }) {
  const selected = options.find(option => option.id === selectedId);
  return <WorkspaceControls regionLabel={label} label={selected?.name || prompt}
    headingIcon={<ChoiceIcon option={selected}/>} defaultExpanded expanded={expanded} onExpandedChange={onExpandedChange} loadedCount={null}>
    <div className="cp-choice-grid" role="group" aria-label={groupLabel}>
      {options.map(option => <Button type="button" key={option.id} size="tile"
        variant={option.id === selectedId ? 'primary' : 'secondary'}
        aria-pressed={option.id === selectedId} onClick={() => onChoose(option.id)}>
        <ChoiceIcon option={option}/><span>{option.name}</span>
      </Button>)}
    </div>
    {children}
  </WorkspaceControls>;
}
