import { useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useMemo, useState, useSyncExternalStore } from "react";
import { useInterviewAnalyticsEvents } from "../../hooks/useInterviewAnalyticsEvents";
import { getToken, sessionClaims, subscribeToken } from "../../services/tokenStorage";
import { fetchInterviewAnalytics } from "../../services/interviewsApi";
import type { AuthUser } from "../../store/slices/authSlice";
import type { AnalyticsTag, InterviewAnalyticsReport } from "../../types/interview";
import InterviewAnalyticsTags from "./InterviewAnalyticsTags";
import InterviewReportMetrics from "./InterviewReportMetrics";
import { destination, mapTime, verifiedParts } from "./interviewPlayback";
import InterviewVideoPlayer from "./InterviewVideoPlayer";

const InterviewTimeline = lazy(() => import("./InterviewTimeline"));

export type AnalyticsViewer = Pick<AuthUser, "id" | "role" | "tenant_id">;
type Props = { interviewId: string; interviewerId: string; viewer: AnalyticsViewer };

export function canReadAnalytics(viewer: AnalyticsViewer | null | undefined, interviewerId: string) {
  return !!viewer?.id && !!viewer.tenant_id && (viewer.role === "Admin" || viewer.role === "HR_Manager" ||
    (viewer.role === "Interviewer" && viewer.id === interviewerId));
}

const messages = {
  pending: "تحلیل در صف پردازش است.",
  processing: "تحلیل مصاحبه در حال انجام است.",
  failed: "تحلیل مصاحبه ناموفق بود. می‌توانید وضعیت را دوباره بررسی کنید.",
  unavailable: "گزارش تحلیل در دسترس نیست.",
};
const statusCode = (error: unknown) => (error as { status?: number } | null)?.status;
const denied = (error: unknown) => [401, 403, 404].includes(statusCode(error) ?? 0);

function ReportContent({ report }: { report: InterviewAnalyticsReport }) {
  const parts = useMemo(() => verifiedParts(report), [report]);
  const [request, setRequest] = useState<{ index: number; seek?: { time: number } }>();
  const part = parts.find(p => p.index === request?.index) ?? parts[0];
  const [message, setMessage] = useState("");
  const [currentTimeMs, setCurrentTimeMs] = useState<number | null>(null);
  const [selection, setSelection] = useState<AnalyticsTag | null>(null);
  const analysisMs = selection && Array.isArray(report.tags) && report.tags.includes(selection) &&
    Number.isSafeInteger(selection.start_ms) && selection.start_ms >= 0 ? selection.start_ms : null;
  const tags = useMemo(() => Array.isArray(report.tags) ? report.tags.filter((tag): tag is AnalyticsTag =>
    typeof tag?.code === "string" && typeof tag.label === "string" && Number.isFinite(tag.start_ms) &&
    tag.start_ms >= 0 && Number.isFinite(tag.end_ms) && tag.end_ms > tag.start_ms &&
    (tag.modality === "audio" || tag.modality === "video" ||
      (tag.modality === "multimodal" && report.synchronization === "synchronized"))) : [], [report]);
  const timeline = useMemo(() => Array.isArray(report.timeline) ? report.timeline.filter(item =>
    Number.isFinite(item?.start_ms) && Number.isFinite(item.end_ms) && item.start_ms >= 0 && item.end_ms > item.start_ms) : [], [report]);
  function target(ms: number, ref?: string) {
    return ref && report.summary?.recording_ref === ref ? destination(parts, ms) : null;
  }
  function navigate(ms: number, tag?: AnalyticsTag) {
    const next = target(ms, tag ? tag.recording_ref : report.summary?.recording_ref);
    setSelection(tag ?? null);
    if (!next) return setMessage("این زمان در محدودهٔ تأییدشدهٔ ضبط قرار ندارد.");
    setMessage("");
    setCurrentTimeMs(null);
    setRequest({ index: next.part.index, seek: { time: next.time } });
  }
  const playback = part ? {
    sourceAuthorized: () => !!part,
    mapToPlaybackMs: (ms: number, ref: string) => target(ms, ref)?.time ?? null,
    onSeek: (ms: number) => {
      if (!selection || target(selection.start_ms, selection.recording_ref)?.time !== ms) throw Error();
      navigate(selection.start_ms, selection);
    },
  } : undefined;
  const stamp = typeof report.completed_at === "string" ? Date.parse(report.completed_at) : NaN;
  return <>
    <div role="status" className="flex flex-wrap gap-x-4 gap-y-1 text-caption text-muted">
      <strong className="text-teal-800 dark:text-teal-300">تحلیل تکمیل شده است.</strong>
      {Number.isFinite(stamp) && <time dateTime={report.completed_at}>زمان تکمیل · {new Date(stamp).toLocaleString("fa-IR")}</time>}
      {typeof report.analysis_version === "string" && report.analysis_version &&
        <span>نسخهٔ تحلیل · <bdi>{report.analysis_version}</bdi></span>}
    </div>
    <aside role="note" aria-label="راهنمای تصمیم‌گیری" className="space-y-1 rounded-xl border-s-4 border-amber-600 bg-amber-50 p-4 text-sm text-amber-950 dark:border-amber-400 dark:bg-amber-950 dark:text-amber-100">
      <h4 className="font-bold">این گزارش فقط به بررسی انسانی کمک می‌کند</h4>
      <p>اندازه‌گیری‌ها توصیف مشاهدات هستند و ممکن است از کیفیت ضبط، دستگاه‌ها، شرایط شبکه و داده‌های ناقص تأثیر بگیرند. از این نتایج نمی‌توان وضعیت روانی، شخصیت یا صداقت کارجو را تعیین کرد. تصمیم استخدام نباید تنها بر پایهٔ این گزارش باشد. بررسی انسانی و توجه به زمینهٔ مصاحبه ضروری است.</p>
    </aside>
    <InterviewReportMetrics report={report} tags={tags} />
    <section aria-label="شواهد و زمان‌بندی" className="grid min-w-0 grid-cols-1 gap-3 border-t border-rule pt-4">
      <h4 className="font-semibold">شواهد و زمان‌بندی</h4>
      {parts.length > 1 && <label>قطعهٔ ضبط <select className="bg-paper" value={part.index} onChange={event => {
        setCurrentTimeMs(null); setMessage(""); setRequest({ index: Number(event.target.value) });
      }}>{parts.map((p, i) => <option value={p.index} key={p.index}>{(i + 1).toLocaleString("fa-IR")}</option>)}</select></label>}
      {part && <p className="text-caption">{part.has_audio
        ? "صدا و تصویر کارجو از یک فایل پخش می‌شوند. زمان گزارش بر اساس مدت قطعه‌های ضبط‌شده است و فاصلهٔ بین ضبط‌ها را شامل نمی‌شود."
        : "تصویر مسیر ضبط‌شدهٔ کارجو نمایش داده می‌شود. مسیر صوتی جداگانه به این فایل افزوده نشده است."}</p>}
      <InterviewVideoPlayer key={part?.identity} interviewId={report.interview_id} part={part}
        playbackVerified={!!part} seek={request?.seek}
        onTimeChange={ms => setCurrentTimeMs(ms === null || !part ? null : mapTime(part, ms, "playback"))} />
      {message && <p role="status">{message}</p>}
      <Suspense fallback={<p role="status">در حال آماده‌سازی خط زمانی مصاحبه…</p>}>
        <InterviewTimeline timeline={timeline} evidence={report.evidence} tags={tags} selection={selection}
          playbackVerified={!!part} currentTimeMs={part ? currentTimeMs : analysisMs} onSeek={navigate} />
      </Suspense>
      <InterviewAnalyticsTags report={report} selection={selection} playback={playback} onSelect={tag => {
        if (part && tag && tags.includes(tag)) navigate(tag.start_ms, tag);
        else { setSelection(tag); setMessage(""); }
      }} />
    </section>
  </>;
}

function AuthorizedReport(props: Props) {
  const token = useSyncExternalStore(subscribeToken, getToken);
  const claims = sessionClaims(token);
  const [initial] = useState(() => ({ authenticated: !!token, sid: claims?.sid }));
  if ((!token && initial.authenticated) || (token?.includes(".") && !claims) ||
      (claims && (claims.sub !== props.viewer.id || claims.tid !== props.viewer.tenant_id ||
        claims.sid !== initial.sid))) {
    return <p role="alert">نشست کاربری تغییر کرده است. دوباره وارد شوید.</p>;
  }
  return <ReportQuery {...props} token={token} />;
}

function ReportQuery({ interviewId, viewer, token }: Props & { token: string | null }) {
  const queryKey = ["interview-analytics", viewer.tenant_id!, viewer.id, viewer.role, interviewId] as const;
  const connected = useInterviewAnalyticsEvents(queryKey, token);
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => fetchInterviewAnalytics(interviewId, signal),
    gcTime: 0,
    staleTime: 3000,
    retry: (count, error) => (statusCode(error) ?? 500) >= 500 && count < 1,
    refetchInterval: query => {
      if (query.state.error) return denied(query.state.error) ? false : 30000;
      const status = query.state.data?.status;
      if (status === "unavailable") return 60000;
      return status === "pending" || status === "processing" ? (connected ? 30000 : 5000) : false;
    },
  });
  const report = query.data;
  const code = statusCode(query.error);
  const retry = <button type="button" className="min-h-11 rounded-lg border border-rule px-3 text-sm hover:bg-wash"
    disabled={query.isFetching} onClick={() => void query.refetch({ cancelRefetch: false })}>{query.isFetching ? "در حال بررسی…" : "بررسی دوباره"}</button>;
  if (query.isPending) return <div role="status" className="grid gap-3 text-sm">
    در حال دریافت گزارش تحلیل…
    <div aria-hidden="true" className="grid grid-cols-2 gap-3 motion-safe:animate-pulse">
      <div className="h-24 rounded-xl bg-wash" /><div className="h-24 rounded-xl bg-wash" />
    </div>
  </div>;
  if (query.isError && (denied(query.error) || report?.status !== "completed")) return <div className="space-y-2">
    <p role="alert" className="text-sm text-red-800 dark:text-red-300">
      {code === 401 ? "نشست شما معتبر نیست. دوباره وارد شوید." :
        code === 403 ? "اجازهٔ مشاهدهٔ این گزارش را ندارید یا رضایت معتبر نیست." :
        code === 404 ? "گزارش مورد نظر پیدا نشد." :
        code ? "دریافت گزارش از سرور ناموفق بود." : "ارتباط با سرور برقرار نشد. اتصال شبکه را بررسی کنید."}
    </p>
    {!denied(query.error) && retry}
  </div>;
  if (!report || report.interview_id !== interviewId) return <p role="alert">{messages.unavailable}</p>;
  if (report.status !== "completed") {
    const waiting = report.status === "pending" || report.status === "processing";
    return <div className="space-y-2">
      <p role={report.status === "failed" ? "alert" : "status"}>{Object.prototype.hasOwnProperty.call(messages, report.status) ? messages[report.status] : messages.unavailable}</p>
      {!waiting && retry}
    </div>;
  }
  return <>
    {query.isError && <div role="status">به‌روزرسانی انجام نشد. آخرین گزارش نمایش داده می‌شود. {retry}</div>}
    <ReportContent key={JSON.stringify([report.interview_id, report.completed_at, report.summary?.recording_ref])} report={report} />
  </>;
}

export default function InterviewAnalyticsPanel(props: Props) {
  if (!canReadAnalytics(props.viewer, props.interviewerId)) return <p role="alert">اجازهٔ مشاهدهٔ گزارش را ندارید.</p>;
  return <section dir="rtl" className="mt-4 grid min-w-0 grid-cols-1 gap-5 text-ink [overflow-wrap:anywhere]" aria-label="گزارش تحلیلی مصاحبه">
    <header className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-heading">گزارش تحلیلی مصاحبه</h3>
      <p className="text-caption text-muted">شناسهٔ مصاحبه · <bdi dir="ltr">{props.interviewId}</bdi></p>
    </header>
    <AuthorizedReport key={JSON.stringify([props.interviewId, props.viewer.tenant_id, props.viewer.id, props.viewer.role])} {...props} />
  </section>;
}
