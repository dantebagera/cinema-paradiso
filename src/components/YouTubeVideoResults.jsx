import StreamSourceList from './StreamSourceList.jsx';

export const formatVideoDuration = seconds => `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, '0')}`;

export default function YouTubeVideoResults({ videos, onChoose, disabled }) {
  return <StreamSourceList disabled={disabled} onChoose={onChoose} items={videos.map(video => ({
    id: video.video_id,
    value: video,
    title: video.title,
    actionLabel: `Play ${video.title}`,
    detail: [video.channel_title || 'YouTube',
      video.duration_seconds > 0 ? formatVideoDuration(video.duration_seconds) : 'Duration unavailable',
      video.embeddable === false ? 'Opens on YouTube' : '',
    ].filter(Boolean).join(' · '),
  }))} />;
}
