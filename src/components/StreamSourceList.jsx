import { Play } from 'lucide-react';
import Button, { ActionLink } from './ui/Button.jsx';
import Badge from './ui/Badge.jsx';

export default function StreamSourceList({ items, onChoose, disabled = false }) {
  return <div className="iptv-source-list">
    {items.map(item => {
      const inactive = disabled || item.disabled;
      const content = <>
        <span className="stream-row-description"><strong dir="auto">{item.title}</strong><small dir="auto">{item.detail}</small>
          {item.status && <Badge kind="status" size="compact">{item.status}</Badge>}
        </span>
        {item.actionText ? <strong>{item.actionText}</strong> : item.disabled
          ? item.hideUnavailable ? null : <small>Unavailable</small>
          : <Play size={18} />}
      </>;
      return item.href && !inactive
        ? <ActionLink key={item.id} variant="streamRow" href={item.href} target="_blank" rel="noopener noreferrer" aria-label={item.actionLabel} onClick={item.onOpen}>{content}</ActionLink>
        : <Button key={item.id} variant="streamRow" type="button" disabled={inactive} className={item.highlighted ? 'stream-row-highlighted' : ''}
          aria-label={item.actionLabel} onClick={() => onChoose(item.value)}>{content}</Button>;
    })}
  </div>;
}
