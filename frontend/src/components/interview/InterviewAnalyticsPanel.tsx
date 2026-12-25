import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchInterviewAnalytics } from "../../services/interviewsApi";
import { useInterviewAnalyticsEvents } from "../../hooks/useInterviewAnalyticsEvents";
import InterviewTimeline from "./InterviewTimeline";
import InterviewVideoPlayer from "./InterviewVideoPlayer";

export default function InterviewAnalyticsPanel({ interviewId }: { interviewId: string }) {
  useInterviewAnalyticsEvents(interviewId);
  const [currentTimeMs, setCurrentTimeMs] = useState<number | null>(null);
  const query = useQuery({
    queryKey: ["interview-analytics", interviewId],
    queryFn: ({ signal }) => fetchInterviewAnalytics(interviewId, signal),
    refetchInterval: query => {
      const status = query.state.data?.status;
      return status === "pending" || status === "processing" ? 5000 : false;
    },
  });
  if (query.isLoading) return <p role="status" className="mt-3 text-caption">در حال دریافت گزارش تحلیل...</p>;
  if (query.isError) return <p role="alert" className="mt-3 text-caption text-red-600">گزارش تحلیل در دسترس نیست.</p>;
  const report = query.data;
  if (!report || report.status !== "completed") return <p role="status" className="mt-3 text-caption">وضعیت گزارش: {report?.status ?? "unavailable"}</p>;
  return <section className="mt-3 grid gap-3 rounded-lg border border-rule bg-wash p-3" aria-label="گزارش تحلیلی مصاحبه">
    <div className="grid grid-cols-2 gap-3 text-caption"><span>کیفیت داده</span><strong>{report.quality_confidence?.overall ?? "اندازه‌گیری نشده"}</strong><span>همگام‌سازی</span><strong>{report.summary?.synchronization ?? "نامشخص"}</strong></div>
    <p className="text-sm leading-7">{report.summary?.text ?? "خلاصه‌ای ثبت نشده است."}</p>
    <InterviewVideoPlayer src={report.playback_url} playbackVerified={report.playback_verified} currentTimeMs={currentTimeMs} onTimeChange={setCurrentTimeMs} />
    <InterviewTimeline timeline={report.timeline} playbackVerified={report.playback_verified} currentTimeMs={currentTimeMs} onSeek={setCurrentTimeMs} />
    <div className="flex flex-wrap gap-2">{(report.tags ?? []).map(tag => <button type="button" key={`${tag.code}-${tag.start_ms}`} className="rounded-full border border-rule px-2 py-1 text-caption" onClick={() => setCurrentTimeMs(tag.start_ms)}>{tag.label}</button>)}</div>
  </section>;
}
