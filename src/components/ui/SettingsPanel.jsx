import { useEffect, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';

// The existing Settings shell/header, shared by every Settings section.
// Native details hides content without unmounting forms or their feature owners.
export default function SettingsPanel({
  as: Tag = 'section', icon: Icon, title, label, text, summary, children,
  feedback, reveal = false, className = '', ...props
}) {
  const [open, setOpen] = useState(false);
  const details = useRef(null);
  useEffect(() => { if (reveal) setOpen(true); }, [reveal]);

  return <Tag {...props} className={`settings-panel ${className}`} onInvalidCapture={() => {
    // Reveal synchronously so native validation can focus the invalid field.
    if (details.current) details.current.open = true;
    setOpen(true);
  }}>
    <details ref={details} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary className="settings-panel-summary">
        <span className="settings-panel-header">
          {Icon && <span className="settings-panel-icon"><Icon size={18} /></span>}
          <span className="settings-panel-heading">
            {label && <span className="settings-panel-label">{label}</span>}
            <h3>{title}</h3>
            {text && <span className="settings-panel-description">{text}</span>}
          </span>
        </span>
        {summary}
        <ChevronDown className="settings-panel-chevron" size={18} aria-hidden="true" />
      </summary>
      <div className="settings-panel-body">{children}</div>
    </details>
    {feedback}
  </Tag>;
}
