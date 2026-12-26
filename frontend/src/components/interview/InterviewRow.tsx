import { useId, useRef, useState } from "react";
import EvaluationForm from "./EvaluationForm";
import InterviewAudioPanel from "./InterviewAudioPanel";
import InterviewAnalyticsPanel, { canReadAnalytics, type AnalyticsViewer } from "./InterviewAnalyticsPanel";
import type { Interview } from "../../types/interview";

interface InterviewRowProps {
  interview: Interview;
  canViewAudio?: boolean;
  viewer?: AnalyticsViewer | null;
}

export default function InterviewRow({ interview, canViewAudio = false, viewer }: InterviewRowProps) {
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [isAudioOpen, setIsAudioOpen] = useState(false);
  const [isAnalyticsOpen, setIsAnalyticsOpen] = useState(false);
  const formId = useId();
  const audioId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const isCompleted = interview.status === "Completed";
  const hasEnded = ["closing", "ready", "recorded", "incomplete", "ended"].includes(interview.media_status ?? "");
  const showAudio = canViewAudio && hasEnded && Boolean(interview.room_id);
  const tabsId = useId();
  const showTabs = hasEnded && canReadAnalytics(viewer, interview.interviewer_id);
  const reporting = showTabs && isAnalyticsOpen;

  return (
    <div dir="rtl" className={`min-w-0 rounded-xl border border-slate-200 dark:border-slate-500 bg-white dark:bg-slate-800 p-4 [overflow-wrap:anywhere] ${reporting ? "xl:col-span-2" : ""}`}>
      <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 break-words">
          <p className="text-sm font-bold text-slate-800 dark:text-slate-200">{interview.candidate_name || "بدون نام"}</p>
          <p className="text-xs text-slate-600 dark:text-slate-300">{interview.job_title}</p>
          {interview.scheduled_at && (
            <p className="mt-1 text-xs text-slate-600 dark:text-slate-300">
              {new Date(interview.scheduled_at).toLocaleString("fa-IR")}
            </p>
          )}
        </div>

        <div hidden={reporting}><div className="flex flex-wrap items-center gap-2">
          {!isCompleted && !hasEnded && interview.room_link && <a className="rounded-md border border-slate-400 px-3 py-1.5 text-xs" href={interview.room_link}>ورود به مصاحبه</a>}
          {showAudio && (
            <button type="button" aria-expanded={isAudioOpen} aria-controls={isAudioOpen ? audioId : undefined}
              aria-label={`${isAudioOpen ? "بستن تحلیل صوت" : "مشاهدهٔ تحلیل صوت"}؛ ${interview.candidate_name || "بدون نام"}`}
              onClick={() => setIsAudioOpen(open => !open)} className="rounded-md border border-rule px-3 py-1.5 text-xs font-semibold hover:bg-wash">
              {isAudioOpen ? "بستن تحلیل صوت" : "تحلیل صوت"}
            </button>
          )}
          {isCompleted ? (
            <span className="rounded-full bg-emerald-100 dark:bg-emerald-950 px-3 py-1 text-xs font-bold text-emerald-700 dark:text-emerald-300">
              تکمیل شده{interview.overall_score !== null ? ` (${interview.overall_score}/۱۰)` : ""}
            </span>
          ) : (
            <button
              ref={trigger}
              aria-expanded={isFormOpen}
              aria-controls={isFormOpen ? formId : undefined}
              aria-label={`${isFormOpen ? "بستن فرم" : "ثبت ارزیابی"}؛ ${interview.candidate_name || "بدون نام"}`}
              onClick={() => setIsFormOpen((open) => !open)}
              className="rounded-md bg-slate-800 dark:bg-slate-700 px-3 py-1.5 text-xs font-semibold text-white dark:text-slate-100 transition-colors hover:bg-slate-950 dark:hover:bg-slate-950"
            >
              {isFormOpen ? "بستن فرم" : "ثبت ارزیابی"}
            </button>
          )}
        </div></div>
      </div>

      {showTabs && <div role="tablist" aria-label="ارزیابی و گزارش مصاحبه" className="mt-4 grid grid-cols-2 border-b border-rule text-sm">
        {["ارزیابی مصاحبه", "گزارش تحلیلی"].map((label, index) => {
          const selected = index === Number(reporting);
          return <button type="button" key={label} role="tab" id={tabsId + "-tab-" + index}
            aria-controls={tabsId + "-panel-" + index} aria-selected={selected} tabIndex={selected ? 0 : -1}
            className="min-h-12 border-b-2 border-transparent px-2 py-2 text-muted hover:bg-wash aria-selected:border-ink aria-selected:font-bold aria-selected:text-ink"
            onClick={() => setIsAnalyticsOpen(index === 1)}
            onKeyDown={event => {
              const next = event.key === "Home" ? 0 : event.key === "End" ? 1 :
                ["ArrowLeft", "ArrowRight"].includes(event.key) ? 1 - index : null;
              if (next === null) return;
              event.preventDefault();
              setIsAnalyticsOpen(next === 1);
              document.getElementById(tabsId + "-tab-" + next)?.focus();
            }}>{label}</button>;
        })}
      </div>}
      <div hidden={reporting} {...(showTabs ? { role: "tabpanel", id: tabsId + "-panel-0", "aria-labelledby": tabsId + "-tab-0", tabIndex: 0 } : {})}>
      {showAudio && isAudioOpen && <InterviewAudioPanel interviewId={interview.interview_id} panelId={audioId} />}

      {!isCompleted && isFormOpen && (
        <div id={formId} className="mt-4">
          <EvaluationForm interview={interview} onSubmitted={() => { setIsFormOpen(false); trigger.current?.focus(); }} />
        </div>
      )}

      {isCompleted && interview.feedback_text && (
        <p className="mt-3 rounded-lg bg-slate-50 dark:bg-slate-900 p-3 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
          {interview.feedback_text}
        </p>
      )}
      {!isCompleted && showTabs && !isFormOpen && !isAudioOpen && <p className="mt-3 text-caption text-muted">برای وارد کردن امتیازها و بازخورد، «ثبت ارزیابی» را انتخاب کنید.</p>}
      </div>
      {showTabs && <div hidden={!reporting} role="tabpanel" id={tabsId + "-panel-1"} aria-labelledby={tabsId + "-tab-1"} tabIndex={0}>
        {reporting && viewer && <InterviewAnalyticsPanel interviewId={interview.interview_id} viewer={viewer} interviewerId={interview.interviewer_id} />}
      </div>}
    </div>
  );
}
