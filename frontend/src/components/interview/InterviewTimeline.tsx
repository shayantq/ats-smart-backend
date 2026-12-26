import { useMemo, useState } from "react";
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, ReferenceLine } from "recharts";
import type { AnalyticsTag, InterviewAnalyticsReport } from "../../types/interview";
import { measurements, stamp, type Point } from "./interviewPlayback";

type Props = {
  timeline?: Point[];
  evidence?: InterviewAnalyticsReport["evidence"];
  tags?: AnalyticsTag[];
  selection?: AnalyticsTag | null;
  playbackVerified?: boolean;
  currentTimeMs?: number | null;
  onSeek?: (timeMs: number, tag?: AnalyticsTag) => void;
};

const pageSize = 120000;
export default function InterviewTimeline({ timeline = [], evidence, tags = [], selection, playbackVerified,
  currentTimeMs = null, onSeek }: Props) {
  const [visible, setVisible] = useState({ audio: true, video: true });
  const [page, setPage] = useState<number | null>(null);
  const points = useMemo(() => measurements(timeline, evidence), [timeline, evidence]);
  const length = points[points.length - 1]?.time ?? 0;
  const maxPage = Math.max(0, Math.ceil(length / pageSize) - 1);
  const start = Math.min(maxPage, page ?? Math.floor((currentTimeMs ?? 0) / pageSize)) * pageSize;
  const end = Math.min(length, start + pageSize);
  const data = useMemo(() => {
    const rows = points.filter(p => p.time >= start && p.time <= end);
    return rows.flatMap((p, i) => {
      const next = rows[i + 1];
      if (!next || !((p.audio !== null && next.audio === null) || (p.video !== null && next.video === null))) return [p];
      return [p, { ...p, time: next.time }];
    });
  }, [points, start, end]);
  const events = useMemo(() => tags.filter(t => t.start_ms >= start && t.start_ms < end)
    .sort((a, b) => a.start_ms - b.start_ms), [tags, start, end]);
  if (!points.length) return <p role="status" className="text-caption">خط زمانی داده‌ای ندارد.</p>;
  const navigate = (ms: number, tag?: AnalyticsTag) => {
    if (playbackVerified && Number.isFinite(ms)) { setPage(null); onSeek?.(ms, tag); }
  };
  return <section aria-label="خط زمانی تحلیل مصاحبه" className="grid min-w-0 grid-cols-1 gap-2 text-caption">
    {!playbackVerified && <p role="note">نگاشت پخش ویدیو تأیید نشده است. مشاهده هم‌زمان روی ویدیو در دسترس نیست.</p>}
    <p>محور زمان از چپ به راست است. فاصله‌های خالی نشان‌دهندهٔ دادهٔ ناموجود یا ناکافی هستند.</p>
    <div className="flex flex-wrap gap-2" role="group" aria-label="فیلترهای خط زمانی">
      {(["audio", "video"] as const).map(key => <button type="button" key={key}
        className="min-h-11 rounded-lg border border-rule px-3 aria-pressed:bg-ink aria-pressed:text-paper focus-visible:outline-2"
        aria-pressed={visible[key]} onClick={() => setVisible(v => ({ ...v, [key]: !v[key] }))}>
        {key === "audio" ? "صوت" : "ویدیو"}</button>)}
    </div>
    {maxPage > 0 && <div className="flex flex-wrap items-center gap-3">
      <button type="button" disabled={!start} onClick={() => setPage(start / pageSize - 1)}>بازهٔ قبل</button>
      <bdi dir="ltr">{stamp(start)} – {stamp(end)}</bdi>
      <button type="button" disabled={end >= length} onClick={() => setPage(start / pageSize + 1)}>بازهٔ بعد</button>
      {page !== null && <button type="button" onClick={() => setPage(null)}>دنبال کردن پخش</button>}
    </div>}
    {currentTimeMs !== null && <p>موقعیت تحلیل · <bdi dir="ltr">{stamp(currentTimeMs)}</bdi></p>}
    {(["audio", "video"] as const).map(key => {
      if (!visible[key]) return null;
      const title = key === "audio" ? "سطح مؤثر صدا (dBFS)" : "اطمینان به کیفیت تصویر (از ۱۰۰)";
      const hasData = data.some(row => row[key] !== null);
      return <figure key={key} className="min-w-0">
        <figcaption>{title}{!hasData && " · اندازه‌گیری معتبر در این بازه موجود نیست."}</figcaption>
        <div dir="ltr" className={hasData ? "h-44 w-full" : "hidden"}>
          <ResponsiveContainer width="100%" height="100%"><LineChart data={data} margin={{ right: 24, left: -18 }}
            onClick={state => {
              const ms = state?.activePayload?.[0]?.payload?.time;
              if (typeof ms === "number") navigate(ms);
            }}>
            <XAxis type="number" domain={[start, end]} dataKey="time" minTickGap={30} tickFormatter={ms => stamp(ms, false)} />
            <YAxis domain={key === "audio" ? ["auto", "auto"] : [0, 100]} />
            <Tooltip labelFormatter={value => stamp(Number(value))} contentStyle={{ direction: "rtl", background: "#fff", color: "#162434" }} />
            <Line name={title} type="stepAfter" dataKey={key} stroke={key === "audio" ? "#0d9488" : "#8b5cf6"}
              strokeWidth={2} isAnimationActive={false} connectNulls={false} dot={false} />
            {events.map((tag, i) => <ReferenceLine key={i} x={tag.start_ms} stroke="currentColor"
              strokeDasharray={selection === tag ? undefined : "2 4"} strokeWidth={selection === tag ? 3 : 1} />)}
            {currentTimeMs != null && <ReferenceLine x={currentTimeMs} stroke="#f59e0b" strokeWidth={3} />}
          </LineChart></ResponsiveContainer>
        </div>
      </figure>;
    })}
    {playbackVerified && <label className="grid gap-1">رفتن به یک اندازه‌گیری
      <select className="min-w-0 rounded-lg border border-rule bg-paper p-2" value=""
        onChange={e => navigate(Number(e.target.value))}>
        <option value="" disabled>زمان تحلیل را انتخاب کنید</option>
        {points.filter(p => p.time >= start && p.time < end && (p.audio !== null || p.video !== null))
          .map(p => <option key={p.time} value={p.time}>{stamp(p.time)} · {p.audio ?? "—"} dBFS · {p.video ?? "—"} از ۱۰۰</option>)}
      </select>
    </label>}
    {events.length > 0 && <div className="flex flex-wrap gap-2" aria-label="رخدادهای خط زمانی">
      {events.map((tag, i) => <button key={i} type="button" disabled={!playbackVerified}
        aria-current={currentTimeMs != null && tag.start_ms <= currentTimeMs && currentTimeMs < tag.end_ms ? "time" : undefined}
        className="min-h-11 rounded-lg border border-rule p-2 aria-pressed:bg-ink aria-pressed:text-paper"
        aria-pressed={selection === tag} onClick={() => navigate(tag.start_ms, tag)}>
        {tag.label} · <bdi dir="ltr">{stamp(tag.start_ms)}</bdi>
        {currentTimeMs != null && tag.start_ms <= currentTimeMs && currentTimeMs < tag.end_ms && " · جاری"}
      </button>)}
    </div>}
  </section>;
}
