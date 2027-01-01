import { Filter, RefreshCcw, CalendarDays, Inbox } from "lucide-react";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAppSelector } from "../../store/hooks";
import { fetchSources } from "../../services/analyticsApi";
import { pools } from "../../services/sourcingApi";
import Insights from "./Insights";

const channels: Record<string, string> = {
  linkedin: "لینکدین", portal: "پرتال کارجو", referral: "معرفی", job_board: "سایت کاریابی",
  agency: "مؤسسه کاریابی", career_site: "صفحه استخدام", manual: "دستی",
  silver_medalist: "گزینه نهایی پیشین", talent_pool: "استخر استعداد", unknown: "نامشخص",
};
const num = (n: number) => n.toLocaleString("fa-IR");
const rate = (n: number | null) => n === null ? "—" : num(n) + "٪";
const field = "rounded-md border border-rule bg-transparent p-2 text-sm";

export default function SourceReport({ jobId }: { jobId?: string }) {
  const viewer = useAppSelector(state => state.auth.user);
  const [filters, setFilters] = useState({ start: "", end: "", source: "", pool_id: "" });
  const invalid = !!filters.end && filters.start > filters.end;
  const allowed = viewer?.role === "Admin" || viewer?.role === "HR_Manager";
  const scope = viewer?.tenant_id + "/" + viewer?.id;
  const list = useQuery({ queryKey: ["pools", scope, "all"], queryFn: () => pools(true), enabled: allowed });
  const params = { ...filters, job_id: jobId, pool_id: filters.pool_id || undefined };
  const report = useQuery({
    queryKey: ["analytics", "sources", viewer?.tenant_id, viewer?.id, jobId, filters],
    queryFn: () => fetchSources(params),
    enabled: allowed && !invalid,
    retry: false,
  });
  if (!allowed) return null;
  const linked = report.data?.items.find(row => row.source === "linkedin");
  return (
    <section dir="rtl" aria-label="عملکرد منابع جذب" className="editorial-panel source-report min-w-0 text-sm">
      <header>
        <div>
          <h2><Filter size={16} aria-hidden />عملکرد منابع جذب</h2>
          {!invalid && !report.isError && report.data && <p><CalendarDays size={14} aria-hidden />از <bdi>{report.data.start}</bdi> تا <bdi>{report.data.end}</bdi> به وقت جهانی</p>}
        </div>
        <button className="source-action" disabled={invalid || report.isFetching} onClick={() => void report.refetch()}>
          <RefreshCcw size={15} aria-hidden />به‌روزرسانی منابع
        </button>
      </header>
      <div className="report-filters">
        {(["start", "end"] as const).map(key => (
          <label key={key} className="grid gap-1">{key === "start" ? "از تاریخ" : "تا تاریخ"}
            <input type="date" className={field} value={filters[key]}
              onChange={e => setFilters({ ...filters, [key]: e.target.value })} />
          </label>
        ))}
        <label className="grid gap-1">منبع جذب
          <select aria-label="منبع جذب" className={field} value={filters.source}
            onChange={e => setFilters({ ...filters, source: e.target.value })}>
            <option value="">همه منابع</option>
            {Object.entries(channels).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
          </select>
        </label>
        <label className="grid gap-1">استخر استعداد
          <select aria-label="استخر استعداد" className={field} value={filters.pool_id}
            onChange={e => setFilters({ ...filters, pool_id: e.target.value })}>
            <option value="">همه استخرها</option>
            {list.data?.map(p => <option value={p.id} key={p.id}>{p.name}</option>)}
          </select>
        </label>
        {list.isError && <button className="source-link" onClick={() => void list.refetch()}>دریافت دوباره استخرها</button>}

      </div>
      {invalid ? <p role="alert">تاریخ شروع باید پیش از پایان یا برابر آن باشد.</p>
        : report.isError ? <p role="alert">دریافت گزارش منابع جذب ممکن نشد.</p>
        : !report.data ? <p role="status">در حال دریافت آمار منابع…</p>
        : <>

          {!report.data.items.length ? <p className="report-empty" role="status"><Inbox size={18} aria-hidden />برای این فیلترها داده‌ای وجود ندارد.</p> : <>
            <Insights key={scope + JSON.stringify(params) + report.dataUpdatedAt} scope={scope} report={report.data}
              filters={{ ...params, start: report.data.start, end: report.data.end }} channels={channels} />
            <h3 className="font-bold">جزئیات به تفکیک منبع</h3>
            <p className="text-xs leading-6">
              افراد بر اساس اولین تماس سازمان در بازه و تبدیل آن‌ها به متقاضی تا امروز شمرده می‌شوند.
              درخواست‌ها بر پایه تاریخ ثبت در بازه و نتیجه فعلی، به اولین منبع جذب نسبت داده می‌شوند.
              ستون ارسال مستقیم، منبع ثبت‌شده روی خود درخواست را نشان می‌دهد.
              سهم استخر مربوط به عضویت دارای رضایت معتبر هنگام ثبت درخواست است.
              معرفی معتبر فقط انتساب قطعی است. منبع اولیهٔ فرد با معرفی تغییر نمی‌کند.
              {filters.pool_id && " فیلتر استخر سوابق افراد دارای عضویت یا ورودی در آن استخر را بررسی می‌کند. سهم استخر می‌تواند از هر استخر فعال سازمان باشد."}
              {jobId && " در نمای آگهی فقط افراد دارای درخواست برای همین آگهی شمارش می‌شوند."}
            </p>
            <div role="region" aria-label="جدول عملکرد منابع جذب" tabIndex={0} className="overflow-x-auto">
              <table className="w-full whitespace-nowrap text-right text-xs">
                <thead><tr>{["منبع", "افراد جدید", "متقاضی", "تبدیل به متقاضی", "درخواست", "استخدام",
                  "نرخ استخدام", "ارسال مستقیم", "معرفی معتبر", "عضویت‌ها", "درخواست از استخر", "استخدام از استخر"]
                  .map(title => <th scope="col" className="p-2" key={title}>{title}</th>)}</tr></thead>
                <tbody>{report.data.items.map(row => (
                  <tr key={row.source} className="border-t border-rule">
                    <th scope="row" className="p-2">{channels[row.source] ?? channels.unknown}</th>
                    {[num(row.candidates), num(row.applicants), rate(row.application_rate), num(row.applications),
                      num(row.hires), rate(row.hire_rate), num(row.submitted), num(row.verified_referrals ?? 0), num(row.memberships),
                      num(row.pool_applications), num(row.pool_hires)]
                      .map((value, i) => <td className="p-2" key={i}>{value}</td>)}
                  </tr>
                ))}</tbody>
              </table>
            </div>
            {linked && linked.imports > 0 && <p className="text-xs leading-6">
              {num(linked.imports)} ورودی لینکدین شامل {num(linked.pdf)} فایل پی‌دی‌اف، {num(linked.json)} ورودی ساختاریافته
              و {num(linked.api)} ورودی مستقیم از سرویس بوده است.
              {" "}{num(linked.accepted)} مورد پذیرفته شده که {num(linked.merges)} مورد آن ادغام شده است.
              {" "}{num(linked.conflicts)} تعارض و {num(linked.failed)} خطا ثبت شده است.
            </p>}
          </>}
        </>}
    </section>
  );
}
