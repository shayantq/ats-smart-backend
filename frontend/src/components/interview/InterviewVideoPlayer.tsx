import { useEffect, useRef, useState } from "react";
import type { PlaybackPart } from "../../types/interview";
import { stamp } from "./interviewPlayback";
import { useRecordingSource } from "./useRecordingSource";

type Props = {
  src?: string | null;
  interviewId?: string;
  part?: PlaybackPart;
  playbackVerified?: boolean;
  seek?: { time: number };
  onTimeChange?: (timeMs: number | null) => void;
};

export default function InterviewVideoPlayer({ src, interviewId, part, playbackVerified, seek, onTimeChange }: Props) {
  const source = useRecordingSource(interviewId ?? "", playbackVerified && interviewId ? part : undefined);
  const ref = useRef<HTMLVideoElement>(null);
  const pending = useRef<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [volume, setVolume] = useState(1);
  const [muted, setMuted] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [error, setError] = useState(false);
  const [notice, setNotice] = useState("");
  const [duration, setDuration] = useState(0);
  const [position, setPosition] = useState(0);
  const url = part ? source.src : src;
  const unavailable = !!source.error || error;

  useEffect(() => {
    const video = ref.current;
    if (!video || !url || unavailable) return;
    if (!video.hasAttribute("src")) video.src = url;
    return () => {
      pending.current = null;
      if (video.getAttribute("src") !== url) return;
      video.removeAttribute("src");
      video.load();
    };
  }, [url, unavailable]);

  useEffect(() => {
    if (source.error) onTimeChange?.(null);
  }, [source.error]);

  function move(time: number) {
    const video = ref.current;
    if (!video || !duration) return;
    setNotice("");
    pending.current = null;
    try {
      if (!Number.isFinite(time) || time < 0 || time > duration * 1000) throw Error();
      pending.current = time;
      video.currentTime = time / 1000;
    } catch {
      pending.current = null;
      setNotice("رفتن به این زمان ممکن نیست.");
    }
  }

  useEffect(() => {
    if (seek && duration && playbackVerified) move(seek.time);
  }, [seek, duration, playbackVerified]);

  function update(video: HTMLVideoElement, completed = false) {
    if (video.seeking || !Number.isFinite(video.currentTime)) return;
    const time = video.currentTime * 1000;
    if (pending.current !== null) {
      if (!completed) return;
      if (Math.abs(time - pending.current) > 250) {
        setNotice("موقعیت درخواستی در ویدیو تأیید نشد.");
        pending.current = null;
        onTimeChange?.(null);
        return;
      }
      pending.current = null;
    }
    setPosition(time);
    onTimeChange?.(time);
  }

  if (!playbackVerified) return <p role="status" className="text-caption">پخش ویدیو تا زمان تأیید نگاشت رسانه در دسترس نیست.</p>;
  if (unavailable) return <div role="alert" className="text-sm">
    {source.error || "خواندن فایل، مدت یا قالب ویدیو ممکن نیست."}
    <button type="button" className="m-2 rounded border border-rule p-2" onClick={() => {
      setError(false); setDuration(0); setPlaying(false); setPosition(0); source.retry();
    }}>تلاش دوباره</button>
  </div>;
  if (!url) return <p role="status">{part ? "در حال دریافت امن قطعهٔ ویدیو…" : "فایل پخش مجاز برای این گزارش در دسترس نیست."}</p>;

  async function toggle() {
    const video = ref.current;
    if (!video) return;
    try {
      if (video.paused) await video.play(); else video.pause();
    } catch { setNotice("پخش در این مرورگر ممکن نشد."); }
  }
  return <section aria-label="پخش ویدیوی مصاحبه" className="grid min-w-0 gap-2 text-sm">
    <video ref={ref} className="aspect-video max-h-96 w-full rounded-xl bg-black" src={url} playsInline
      preload="metadata" onLoadedMetadata={event => {
        const video = event.currentTarget;
        if (!Number.isFinite(video.duration) || video.duration <= 0 ||
            (part && Math.abs(video.duration * 1000 - part.duration_ms) > 250)) {
          setError(true); onTimeChange?.(null); return;
        }
        video.playbackRate = speed;
        video.muted = muted;
        video.volume = volume;
        setDuration(video.duration);
      }}
      onError={() => { setError(true); onTimeChange?.(null); }}
      onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
      onSeeked={e => update(e.currentTarget, true)} onTimeUpdate={e => update(e.currentTarget)} />
    {!duration && <p role="status">در حال بارگذاری ویدیو…</p>}
    {notice && <p role="alert">{notice}</p>}
    <div role="group" aria-label="کنترل‌های پخش"
      className="flex min-w-0 flex-wrap items-center gap-3 [&_button]:min-h-11 [&_button]:rounded-lg [&_button]:border [&_button]:border-rule [&_button]:px-2 [&_:focus-visible]:outline-2">
      <input className="w-full min-w-0" dir="ltr" aria-label="پیشرفت ویدیو" type="range" min="0"
        max={duration * 1000} step="1" value={position} disabled={!duration} aria-valuetext={stamp(position)}
        onChange={event => move(Number(event.target.value))} />
      <button type="button" disabled={!duration} onClick={() => void toggle()}>{playing ? "توقف" : "پخش"}</button>
      <bdi dir="ltr">{stamp(position, false)} / {stamp(duration * 1000, false)}</bdi>
      <button type="button" aria-pressed={muted} onClick={() => {
        if (ref.current) ref.current.muted = !muted;
        setMuted(!muted);
      }}>{muted ? "وصل صدا" : "قطع صدا"}</button>
      <input aria-label="بلندی صدا" dir="ltr" type="range" min="0" max="1" step="0.05" value={volume}
        onChange={event => {
          const next = Number(event.target.value);
          setVolume(next);
          if (ref.current) ref.current.volume = next;
        }} />
      <label>سرعت <select className="rounded border border-rule bg-paper p-2" value={speed}
        onChange={event => {
          const next = Number(event.target.value);
          setSpeed(next);
          if (ref.current) ref.current.playbackRate = next;
        }}>
        {[0.5, 1, 1.25, 1.5, 2].map(n => <option key={n} value={n}>{n.toLocaleString("fa-IR")} برابر</option>)}
      </select></label>
      {document.fullscreenEnabled && <button type="button" onClick={() => {
        void ref.current?.requestFullscreen().catch(() => setNotice("نمایش تمام‌صفحه در دسترس نیست."));
      }}>تمام‌صفحه</button>}
    </div>
  </section>;
}
