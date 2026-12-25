import { useState } from "react";
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, ReferenceLine } from "recharts";

type Point = { start_ms?: number; end_ms?: number; audio?: number | null; video?: number | null };
type Props = { timeline?: Point[]; playbackVerified?: boolean; currentTimeMs?: number | null; onSeek?: (timeMs: number) => void };
export default function InterviewTimeline({ timeline, playbackVerified = false, currentTimeMs = null, onSeek }: Props) {
  const [visible, setVisible] = useState({ audio: true, video: true });
  const points = (timeline ?? []).filter(point => typeof point.start_ms === "number").map(point => ({
    time: Math.round((point.start_ms ?? 0) / 1000), audio: point.audio ?? null, video: point.video ?? null,
  }));
  if (!points.length) return <p role="status" className="text-caption">خط زمانی داده‌ای ندارد.</p>;
  const handleChartClick = (state: { activePayload?: Array<{ payload?: { time?: number } }> }) => {
    const seconds = state.activePayload?.[0]?.payload?.time;
    if (typeof seconds === "number" && playbackVerified) onSeek?.(seconds * 1000);
  };
  return <section aria-label="خط زمانی تحلیل مصاحبه" className="grid gap-2">
    {!playbackVerified && <p role="note" className="text-caption text-muted">نگاشت پخش ویدیو تأیید نشده است. مشاهده هم‌زمان روی ویدیو در دسترس نیست.</p>}
    <div className="flex flex-wrap gap-2 text-caption" role="group" aria-label="فیلترهای خط زمانی">
      <button type="button" aria-pressed={visible.audio} onClick={() => setVisible(value => ({ ...value, audio: !value.audio }))}>صوت</button>
      <button type="button" aria-pressed={visible.video} onClick={() => setVisible(value => ({ ...value, video: !value.video }))}>ویدیو</button>
    </div>
    <div dir="ltr" className="h-48 w-full"><ResponsiveContainer width="100%" height="100%"><LineChart data={points} onClick={handleChartClick}>
      <XAxis dataKey="time" tickFormatter={value => `${value}s`} /><YAxis /><Tooltip />
      {visible.audio && <Line type="monotone" dataKey="audio" stroke="#38bdf8" connectNulls={false} dot={false} />}
      {visible.video && <Line type="monotone" dataKey="video" stroke="#a78bfa" connectNulls={false} dot={false} />}
      {currentTimeMs != null && <ReferenceLine x={Math.round(currentTimeMs / 1000)} stroke="#f59e0b" />}
    </LineChart></ResponsiveContainer></div>
  </section>;
}
