import { useEffect, useRef, useState } from "react";

type Props = {
  src?: string | null;
  playbackVerified?: boolean;
  currentTimeMs?: number | null;
  onTimeChange?: (timeMs: number) => void;
};

export default function InterviewVideoPlayer({ src, playbackVerified = false, currentTimeMs, onTimeChange }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [volume, setVolume] = useState(1);
  const [error, setError] = useState(false);
  const [duration, setDuration] = useState(0);
  const [position, setPosition] = useState(0);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    if (currentTimeMs == null || !videoRef.current || !playbackVerified) return;
    if (Math.abs(videoRef.current.currentTime * 1000 - currentTimeMs) > 250) videoRef.current.currentTime = currentTimeMs / 1000;
  }, [currentTimeMs, playbackVerified]);

  if (!playbackVerified) return <p role="status" className="text-caption">پخش ویدیو تا زمان تأیید نگاشت رسانه در دسترس نیست.</p>;
  if (!src) return <p role="status" className="text-caption">فایل پخش مجاز برای این گزارش در دسترس نیست.</p>;
  if (error) return <p role="alert" className="text-caption text-red-600">پخش ویدیو با خطا روبه‌رو شد.</p>;

  const togglePlay = async () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) await video.play(); else video.pause();
  };
  const toggleFullscreen = async () => {
    const video = videoRef.current;
    if (!video) return;
    if (document.fullscreenElement) await document.exitFullscreen(); else await video.requestFullscreen();
  };
  return <section aria-label="پخش ویدیوی مصاحبه" className="grid gap-2">
    <video
      ref={videoRef}
      className="aspect-video w-full rounded-md bg-black"
      src={src}
      preload="metadata"
      onLoadedMetadata={event => { setError(false); setLoaded(true); setDuration(event.currentTarget.duration); }}
      onError={() => setError(true)}
      onPlay={() => setPlaying(true)}
      onPause={() => setPlaying(false)}
      onTimeUpdate={event => { const next = event.currentTarget.currentTime; setPosition(next); onTimeChange?.(next * 1000); }}
    />
    {!loaded && <p role="status" className="text-caption">در حال بارگذاری ویدیو...</p>}
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="کنترل‌های پخش">
      <button type="button" onClick={() => void togglePlay()} aria-label={playing ? "توقف" : "پخش"}>{playing ? "توقف" : "پخش"}</button>
      <label className="flex items-center gap-1 text-caption">صدا
        <input aria-label="بلندی صدا" type="range" min="0" max="1" step="0.05" value={volume} onChange={event => { const next = Number(event.target.value); setVolume(next); if (videoRef.current) videoRef.current.volume = next; }} />
      </label>
      <input aria-label="پیشرفت ویدیو" type="range" min="0" max={duration || 0} step="0.01" value={Math.min(position, duration || 0)} disabled={!duration} onChange={event => { const next = Number(event.target.value); setPosition(next); if (videoRef.current) videoRef.current.currentTime = next; onTimeChange?.(next * 1000); }} />
      <button type="button" onClick={() => void toggleFullscreen()}>تمام‌صفحه</button>
    </div>
  </section>;
}
