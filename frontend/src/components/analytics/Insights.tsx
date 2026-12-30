import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchDetails } from "../../services/analyticsApi";
import type { Report, SourceFilters, Trend } from "../../services/analyticsApi";
import { states, methods } from "../../services/sourcingApi";

const cards = [
  ["sourced", "جذب از لینکدین", "افراد یکتا با اولین تماس از طریق ورود پروفایل"],
  ["imports", "ورودی لینکدین", "همه درخواست‌های ورود، شامل لغوشده‌ها"],
  ["accepted", "ورود موفق", "پذیرفته‌شده، شامل ادغام‌ها"],
  ["duplicates", "موارد مشابه", "تعارض باز یا ادغام تأییدشده"],
  ["hires", "استخدام", "درخواست‌های ثبت‌شده در بازه با وضعیت فعلی استخدام"],
] as const;
const funnel = [["candidates", "افراد جدید"], ["applicants", "دارای درخواست"], ["hired_candidates", "استخدام‌شده"]] as const;
const names: Record<string, string> = {
  ...states, sourced: "پروفایل", applied: "متقاضی", member: "عضویت", exit: "خروج",
  Hired: "استخدام", Rejected: "رد شده", Draft: "پیش‌نویس", Screening: "غربالگری",
  Offer: "پیشنهاد", Accepted: "پذیرفته‌شده", "Technical Interview": "مصاحبه فنی",
};
const n = (value: number) => value.toLocaleString("fa-IR");
type Props = { scope: string; report: Report; filters: SourceFilters; channels: Record<string, string> };

function Calendar({ report, membership }: { report: Report; membership: boolean }) {
  const values = new Map(report.series.map(point => [point.date, point]));
  const date = new Date(report.start);
  if (report.bucket !== "day") date.setUTCDate(1);
  if (report.bucket === "year") date.setUTCMonth(0);
  const points: Trend[] = [];
  while (date.getTime() <= Date.parse(report.end)) {
    const key = date.toISOString().slice(0, 10);
    points.push(values.get(key) ?? { date: key, memberships: 0, departures: 0, applications: 0, hires: 0 });
    if (report.bucket === "year") date.setUTCFullYear(date.getUTCFullYear() + 1);
    else if (report.bucket === "month") date.setUTCMonth(date.getUTCMonth() + 1);
    else date.setUTCDate(date.getUTCDate() + 1);
  }
  const [a, b] = membership ? ["memberships", "departures"] as const : ["applications", "hires"] as const;
  const [left, right] = membership ? ["عضویت جدید", "خروج"] : ["درخواست", "استخدام از همان درخواست‌ها"];
  const max = Math.max(1, ...points.flatMap(p => [p[a], p[b]]));
  const [selected, select] = useState(points.length - 1);
  const point = points[selected];
  const title = (p: Trend) => p.date.slice(0, report.bucket === "day" ? 10 : report.bucket === "month" ? 7 : 4)
      + " · " + n(p[a]) + " " + left + " · " + n(p[b]) + " " + right;
  return <section className="source-box">
    <h3 className="font-bold">{membership ? "تغییر عضویت استخرها" : "روند ثبت درخواست و استخدام"}</h3>
    <div className="flex flex-wrap gap-4 text-xs">
      <span><span className="me-1 inline-block h-3 w-3 rounded-sm bg-teal-600" />{left}</span>
      <span><span className="me-1 inline-block h-3 w-3 rounded-sm bg-amber-500" />{right}</span>
      <span>بیشینه {n(max)}</span>
    </div>
    <div dir="ltr" className="flex h-36 gap-1 overflow-x-auto border-b border-rule bg-wash px-1 pt-2">
      {points.map((p, i) => <button key={p.date} title={title(p)} aria-label={title(p)} aria-pressed={i === selected}
        onFocus={() => select(i)} onClick={() => select(i)} onMouseEnter={() => select(i)}
        className="flex min-w-6 flex-1 items-end justify-center gap-px aria-pressed:bg-slate-400/20">
        <span className="w-1/2 max-w-7 rounded-t bg-teal-600" style={{ height: p[a] / max * 100 + "%" }} />
        <span className="w-1/2 max-w-7 rounded-t bg-amber-500" style={{ height: p[b] / max * 100 + "%" }} />
      </button>)}
    </div>
    <div dir="ltr" className="flex justify-between text-xs text-muted"><span>{report.start}</span><span>{report.end}</span></div>
    {point && <p className="text-xs" aria-live="polite">{title(point)}</p>}
  </section>;
}

export default function Insights({ report, scope, filters, channels }: Props) {
  const [detail, setDetail] = useState({ metric: "", label: "", source: "", offset: 0 });
  const { metric, source, offset } = detail;
  const query = useQuery({
    queryKey: ["analytics", "sources", "detail", scope, filters, detail],
    queryFn: () => fetchDetails({ ...filters, source: source || filters.source }, metric, offset),
    enabled: !!metric, retry: false, gcTime: 0,
  });
  const open = (metric: string, label: string, source = "") => {
    setDetail({ metric, label, source, offset: 0 });
    requestAnimationFrame(() => document.getElementById("source-details")?.focus());
  };
  const sum = (key: typeof cards[number][0] | typeof funnel[number][0] | "memberships" | "departures") =>
    report.items.reduce((s, row) => s + row[key], 0);
  const total = sum("candidates");
  const max = Math.max(1, ...report.items.map(r => r.applications));
  return <>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
      {cards.map(([key, title, caption]) =>
        <button key={key} className="source-box flex flex-col text-start hover:bg-wash aria-pressed:border-teal-600"
          aria-pressed={metric === key && !source} onClick={() => open(key, title)}>
          <span className="font-semibold">{title} ←</span>
          <strong className="text-3xl tabular-nums text-teal-800 dark:text-teal-300">{n(sum(key))}</strong>
          <span className="text-xs leading-5 text-muted">{caption}</span>
        </button>)}
    </div>
    {metric && <section id="source-details" tabIndex={-1} className="source-box">
      <div className="flex justify-between"><h3 className="font-bold">جزئیات {detail.label} {channels[source]}</h3>
        <button className="source-link" onClick={() => setDetail({ ...detail, metric: "" })}>بستن جزئیات</button></div>
      {query.isLoading ? <p role="status">در حال دریافت…</p> : query.isError ?
        <button className="source-link" onClick={() => void query.refetch()}>دریافت ناموفق بود، تلاش مجدد</button> :
        !query.data?.items.length ? <p>رکوردی برای این شاخص وجود ندارد.</p> :
          query.data.items.map(item => <div key={item.id} className="flex flex-wrap justify-between gap-2 border-t border-rule py-2">
            <span>{item.name || (item.person ? "پرونده با دسترسی محدود" : "ورودی")} <bdi>{(item.person || item.id).slice(0, 8)}</bdi></span>
            <span>{channels[item.source]} {item.method && methods[item.method]}</span>
            <span>{names[item.state] || "در جریان"}</span>
            <time>{new Date(item.ts).toLocaleDateString("fa-IR", { timeZone: "UTC" })}</time>
          </div>)}
      {offset > 0 && <button className="source-link" onClick={() => setDetail({ ...detail, offset: offset - 25 })}>قبلی</button>}
      {query.data?.next && <button className="source-link" onClick={() => setDetail({ ...detail, offset: offset + 25 })}>بعدی</button>}
    </section>}
    <div className="grid min-w-0 gap-4 lg:grid-cols-2">
      <section className="source-box">
        <h3 className="font-bold">تبدیل افراد جدید تا امروز</h3>
        {funnel.map(([key, title]) => <button key={key} className="block w-full text-start" onClick={() => open(key, title)}>
          <span className="mb-1 flex justify-between">{title}<span>{n(sum(key))} · {total ? n(Math.round(sum(key) * 10000 / total) / 100) + "٪" : "—"}</span></span>
          <span className="block rounded bg-wash"><span className="block h-4 rounded bg-teal-600"
            style={{ width: sum(key) / Math.max(1, total) * 100 + "%" }} /></span>
        </button>)}
      </section>
      <section className="source-box">
        <h3 className="font-bold">درخواست‌ها بر پایه اولین منبع جذب</h3>
        {report.items.slice().sort((a,b) => b.applications - a.applications).map(row =>
          <button key={row.source} className="block w-full text-start" onClick={() => open("applications", "درخواست‌ها", row.source)}>
            <span className="mb-1 flex justify-between">{channels[row.source]}<span>{n(row.applications)} درخواست · {n(row.hires)} استخدام</span></span>
            <span className="block rounded bg-wash"><span className="block h-3 rounded bg-indigo-500"
              style={{ width: row.applications / max * 100 + "%" }} /></span>
          </button>)}
      </section>
      <Calendar report={report} membership={false} />
      <Calendar report={report} membership />
    </div>
    <div className="flex flex-wrap items-center gap-3">
      <strong>رشد خالص عضویت‌ها <bdi>{n(sum("memberships") - sum("departures"))}</bdi></strong>
      <button className="source-link" onClick={() => open("memberships", "عضویت‌ها")}>{n(sum("memberships"))} عضویت جدید</button>
      <button className="source-link" onClick={() => open("departures", "خروج‌ها")}>{n(sum("departures"))} خروج</button>
      <span className="text-xs text-muted">انتقال شامل یک خروج و یک عضویت است. سوابق ناشناس‌شده در آمار عضویت لحاظ نمی‌شوند.</span>
    </div>
  </>;
}
