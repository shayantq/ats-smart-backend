import { useState } from "react";
import { useAppSelector } from "../../store/hooks";
import InterviewList from "./InterviewList";

function getTodayDateString(): string {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export default function TodayInterviewsPanel() {
  const [view, setView] = useState<"today" | "pending" | "recorded">("today");
  const todayDate = getTodayDateString();
  const canViewAudio = useAppSelector(state => ["Admin", "HR_Manager"].includes(state.auth.user?.role ?? ""));
  const canViewRecorded = useAppSelector(state => ["Admin", "HR_Manager", "Interviewer"].includes(state.auth.user?.role ?? ""));
  const views = {
    today: { label: "امروز", filters: { date: todayDate }, empty: "امروز مصاحبه‌ای زمان‌بندی نشده." },
    pending: { label: "ارزیابی‌های معوق", filters: { status: "Pending" as const }, empty: "هیچ فرم ارزیابی معوقه‌ای نیست." },
    recorded: { label: "ضبط‌شده‌ها", filters: { recorded: true }, empty: "مصاحبه‌ای با ضبط نهایی پیدا نشد." },
  };
  const selectedView = view === "recorded" && !canViewRecorded ? "today" : view;
  const { filters, empty } = views[selectedView];

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-bold">مصاحبه‌ها</h2>
        <div role="group" aria-label="فیلتر مصاحبه‌ها" className="flex flex-wrap gap-2">
          {(["today", "pending", "recorded"] as const).filter(key => key !== "recorded" || canViewRecorded).map(key => (
            <button key={key} type="button" aria-pressed={selectedView === key} onClick={() => setView(key)}
              className={`rounded border border-rule px-3 py-1.5 text-caption ${selectedView === key ? "bg-wash font-bold" : "hover:bg-wash"}`}>
              {views[key].label}
            </button>
          ))}
        </div>
      </div>
      <InterviewList key={selectedView} filters={filters} emptyMessage={empty} canViewAudio={canViewAudio} />
    </div>
  );
}
