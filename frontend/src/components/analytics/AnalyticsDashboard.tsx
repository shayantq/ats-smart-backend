/**
 * تب «داشبورد تحلیلی» — بخش پنل ادمین/HR (Task «پیاده‌سازی داشبوردهای
 * تحلیلی پنج‌گانه»، دو مورد اول: قیف استخدام + روند ثبت درخواست‌ها؛ بقیه‌ی
 * نمودارها در تسک‌های بعدی به همین کامپوننت اضافه می‌شوند).
 *
 * هر دو کارت مستقل از هم بارگذاری/رفرش می‌شوند (دو useQuery جدا) تا کند
 * بودن یکی، دیگری را بلاک نکند.
 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAppSelector } from "../../store/hooks";
import ChartSkeleton from "./ChartSkeleton";
import SourceReport from "./SourceReport";
import RecruitmentFunnelChart from "./RecruitmentFunnelChart";
import ApplicationsTrendChart from "./ApplicationsTrendChart";
import { fetchApplicationsTrend, fetchRecruitmentFunnel } from "../../services/analyticsApi";

interface AnalyticsDashboardProps {
  /** شناسه‌ی آگهی فعلاً بارگذاری‌شده در بخش موقت بالای داشبورد (اختیاری) */
  jobId?: string;
}

const TREND_DAY_OPTIONS = [7, 30, 90] as const;

function ErrorState({ message }: { message: string }) {
  return (
    <p className="rounded-lg border border-red-200 dark:border-red-400 bg-red-50 dark:bg-red-950 p-6 text-center text-sm text-red-600 dark:text-red-300">{message}</p>
  );
}

function RefreshButton({ onClick, isFetching }: { onClick: () => void; isFetching: boolean }) {
  return (
    <button
      onClick={onClick}
      disabled={isFetching}
      className="shrink-0 rounded-md border border-slate-500 dark:border-slate-500 px-3 py-1.5 text-xs font-semibold text-slate-600 dark:text-slate-300 transition-colors hover:bg-slate-50 dark:hover:bg-slate-900 disabled:cursor-not-allowed disabled:opacity-50"
    >
      {isFetching ? "در حال به‌روزرسانی..." : "به‌روزرسانی"}
    </button>
  );
}

export default function AnalyticsDashboard({ jobId }: AnalyticsDashboardProps) {
  const [scopeToJob, setScopeToJob] = useState(false);
  const [trendDays, setTrendDays] = useState<number>(30);

  const scopedJobId = scopeToJob && jobId ? jobId : undefined;
  const viewer = useAppSelector(state => state.auth.user);
  const allowed = viewer?.role === "Admin" || viewer?.role === "HR_Manager";

  const funnelQuery = useQuery({
    queryKey: ["analytics", "funnel", viewer?.tenant_id, viewer?.id, scopedJobId ?? "all"],
    enabled: allowed,
    queryFn: () => fetchRecruitmentFunnel({ jobId: scopedJobId }),
  });

  const trendQuery = useQuery({
    queryKey: ["analytics", "trend", viewer?.tenant_id, viewer?.id, trendDays, scopedJobId ?? "all"],
    enabled: allowed,
    queryFn: () => fetchApplicationsTrend({ days: trendDays, jobId: scopedJobId }),
  });

  if (!allowed) return <p role="alert">گزارش برای مدیران منابع انسانی و مدیران سازمان است.</p>;
  return (
    <div className="flex flex-col gap-6">
      {jobId && (
        <label className="flex w-fit items-center gap-2 text-xs font-semibold text-slate-600 dark:text-slate-300">
          <input
            type="checkbox"
            checked={scopeToJob}
            onChange={(event) => setScopeToJob(event.target.checked)}
            className="h-3.5 w-3.5 rounded border-slate-500 dark:border-slate-500"
          />
          فقط برای آگهی انتخاب‌شده در بالای صفحه
        </label>
      )}

      <SourceReport jobId={scopedJobId} />
      <h2 className="text-heading">روند کلی و مراحل استخدام</h2>
      <p className="text-sm text-muted">این دو نمودار از فیلتر آگهی و بازه مستقل خود استفاده می‌کنند.</p>
      <div className="grid min-w-0 grid-cols-1 gap-x-10 gap-y-6 xl:grid-cols-2">
        <section className="editorial-panel">
          <div className="mb-3 flex items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-slate-800 dark:text-slate-200">قیف استخدام</h2>
              <p className="text-xs text-slate-600 dark:text-slate-300">تعداد کارجویان و نرخ تبدیل در هر مرحله از فرآیند</p>
            </div>
            <RefreshButton onClick={() => void funnelQuery.refetch()} isFetching={funnelQuery.isFetching} />
          </div>

          {funnelQuery.isLoading && <ChartSkeleton heightClass="h-80" />}
          {funnelQuery.isError && <ErrorState message="خطا در دریافت داده‌ی قیف استخدام. این بخش فقط برای Admin/HR_Manager است؛ دسترسی یا اتصال به سرور را بررسی کنید." />}
          {funnelQuery.data && <RecruitmentFunnelChart stages={funnelQuery.data.stages} />}
        </section>

        <section className="editorial-panel">
          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-slate-800 dark:text-slate-200">روند ثبت درخواست‌ها</h2>
              <p className="text-xs text-slate-600 dark:text-slate-300">تعداد درخواست‌های ثبت‌شده به تفکیک روز</p>
            </div>
            <div className="flex items-center gap-2">
              <select aria-label="بازه روند ثبت درخواست"
                value={trendDays}
                onChange={(event) => setTrendDays(Number(event.target.value))}
                className="rounded-md border border-slate-500 dark:border-slate-500 px-2 py-1 text-xs"
              >
                {TREND_DAY_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option} روز اخیر
                  </option>
                ))}
              </select>
              <RefreshButton onClick={() => void trendQuery.refetch()} isFetching={trendQuery.isFetching} />
            </div>
          </div>

          {trendQuery.isLoading && <ChartSkeleton heightClass="h-72" />}
          {trendQuery.isError && <ErrorState message="خطا در دریافت داده‌ی سری زمانی. این بخش فقط برای Admin/HR_Manager است؛ دسترسی یا اتصال به سرور را بررسی کنید." />}
          {trendQuery.data && <ApplicationsTrendChart series={trendQuery.data.series} />}
        </section>
      </div>
    </div>
  );
}
