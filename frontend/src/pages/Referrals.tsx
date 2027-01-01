import "./referralAdmin.css";
import { Inbox } from "lucide-react";
import Opportunities from "./Opportunities";
import PersonalReferrals from "./PersonalReferrals";
import { EmptyState } from "../components/WorkspaceUI";
import { useSearchParams } from "react-router-dom";
import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../services/apiClient";
import { useAppSelector } from "../store/hooks";
import ReferralRewards, { Board, ReferralDate } from "./ReferralRewards";

type Terms = { amount: string; currency: string; probation_days: number };
type Job = Terms & {
  id: string;
  title: string;
  required_seniority: string | null;
};
type Policy = Terms & {
  id: string;
  job_id?: string;
  title?: string;
  version: number;
  created_at: string;
  seniority?: string;
  retired_at?: string;
};
type Link = {
  id: string;
  code: string;
  job_id: string;
  title: string;
  created_at: string;
  status: "revoked" | "active" | "closed" | "expired";
  active: boolean;
  clicks: number;
  registrations: number;
  applications: number;
};
type EventRow = { at: string; state: string };
type Entry = {
  progress?: EventRow[];
  financial?: EventRow[];
  reward?: string;
  amount?: string;
  currency?: string;
  notices?:
    | { id: string; content: string; is_read: boolean; created_at: string }[]
    | null;
  id: string;
  state: string;
  title: string;
  kind: string;
  employee?: string;
  contact?: string;
  created_at: string;
  delivery?: string;
  candidate_name?: string;
  note?: string;
  has_resume?: boolean;
};
type Me = {
  capabilities: string[];
};
type People = {
  users: {
    id: string;
    email: string;
    role: string;
    caps: string[];
    phone_checked: boolean;
  }[];
  invites: { id: string; email: string; kind: string; delivery: string }[];
};
const names: Record<string, string> = {
  suppressed: "ارسال متوقف شد",
  failed: "ارسال ناموفق",
  verified: "معرفی معتبر",
  self: "هم‌پوشانی هویت معرف و کارجو",
  unavailable: "معرفی غیرفعال یا نامعتبر",
  verification_required: "بدون تأیید کارجو",
  consent: "رضایت یا هویت ناقص",
  prior_application: "درخواست قبلی در بازهٔ ۹۰روزه",
  already_attributed: "انتساب قبلی برای این شغل",
  identity_conflict: "ابهام در تطبیق هویت",
  no_policy: "نبود سیاست پاداش",
  conflict: "تعارض هنگام ثبت",
  Admin: "مدیر",
  HR_Manager: "منابع انسانی",
  Interviewer: "مصاحبه‌کننده",
  Employee: "کارمند",
  Finance: "امور مالی",
  pending: "در انتظار",
  accepted: "تأیید معرفی",
  declined: "رد دعوت",
  expired: "منقضی",
  revoked: "لغو شده",
  queued: "در صف",
  sending: "در حال ارسال",
  sent: "پذیرفته‌شده توسط سرویس ایمیل",
  uncertain: "ارسال نامشخص",
  attributed: "انتساب معتبر",
  applied: "ثبت درخواست",
  interview: "مصاحبه",
  offer: "پیشنهاد همکاری",
  hired: "استخدام",
  rejected: "پایان فرایند",
  void: "باطل",
  eligible: "واجد شرایط",
  approved: "تأیید مالی",
  paid: "پرداخت شده",
  cancelled: "لغو شده",
};
const fa = (n: number) => n.toLocaleString("fa-IR");
const day = (s: string) => new Date(s).toLocaleDateString("fa-IR");
export const money = (t: Pick<Terms, "amount" | "currency">) => {
  const [whole, fraction] = t.amount.split(".");
  const value =
    whole.replace(/\B(?=(\d{3})+(?!\d))/g, "٬") +
    (fraction ? "٫" + fraction : "");
  return value.replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[+d]) + " " + t.currency;
};
const api = <T,>(path: string, method = "GET", body?: unknown) =>
  apiRequest<T>("/referrals/" + path, {
    method,
    body: body instanceof FormData ? body : JSON.stringify(body),
  });
const titles = {
  manage: "معرفی‌های سازمان",
  decisions: "بررسی انتساب‌ها",
  jobs: "فرصت‌های شغلی",
  links: "لینک‌های من",
  direct: "معرفی مستقیم",
  history: "پیگیری معرفی",
  rewards: "پاداش‌ها",
  board: "رتبه‌بندی معرفی",
  policies: "سیاست پاداش",
  staff: "اعضا و دسترسی‌ها",
};
type Tab = keyof typeof titles;
const box = "source-box bg-[var(--surface)]";
const row =
  "flex min-w-0 flex-wrap items-center justify-between gap-3 border-b border-rule py-4";
const label = "block space-y-2 text-sm font-medium";
const empty = (
  <EmptyState icon={Inbox} title="هنوز موردی در این بخش ثبت نشده است." />
);

function revealSection(button: HTMLButtonElement | null) {
  const bar = button?.parentElement;
  if (!button || !bar || bar.scrollWidth <= bar.clientWidth) return;
  const item = button.getBoundingClientRect();
  const bounds = bar.getBoundingClientRect();
  if (item.left < bounds.left || item.right > bounds.right) {
    bar.scrollBy({ left: (item.left + item.right - bounds.left - bounds.right) / 2 });
  }
}

export default function Referrals() {
  const user = useAppSelector((s) => s.auth.user)!;
  const manager = ["Admin", "HR_Manager"].includes(user.role);
  const admin = user.role === "Admin";
  const [params, setParams] = useSearchParams();
  const tab = (params.get("section") ??
    (manager ? "manage" : user.role === "Finance" ? "rewards" : "jobs")) as Tab;
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Policy>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [filters, setFilters] = useState("");
  const ledger = tab === "history" || tab === "rewards";
  const query = useQuery({
    queryKey: [
      "referrals",
      user.id,
      user.tenant_id,
      user.role,
      tab,
      tab === "decisions" ? offset : 0,
    ],
    gcTime: 0,
    refetchInterval: 30000,
    retry: false,
    refetchOnWindowFocus: true,
    queryFn: async ({ signal }) => {
      const me = await apiRequest<Me>("/referrals/me/?capabilities_only=true", {
        signal,
      });
      const employee = me.capabilities.includes("employee");
      const minimal =
        ledger &&
        (employee ||
          (tab === "rewards" &&
            (manager || me.capabilities.includes("finance"))));
      const [jobs, links, policies, people, decisions] = await Promise.all([
        !minimal && (employee || manager) ? api<Job[]>("jobs/") : [],
        !minimal && employee ? api<Link[]>("links/") : [],
        !minimal && manager ? api<Policy[]>("policies/") : [],
        !minimal && admin ? api<People>("staff/") : undefined,
        !minimal && manager && tab === "decisions"
          ? api<{
              items: {
                application_id: string;
                title: string;
                reason: string;
                competing: boolean;
                state?: string;
                milestones?: { stage: string; email: string; at: string }[];
                checked_at: string;
              }[];
              more: boolean;
            }>("decisions/?offset=" + offset)
          : undefined,
      ]);
      return {
        me,
        jobs,
        links,
        policies,
        people,
        employee,
        decisions,
      };
    },
  });
  const list = useQuery({
    queryKey: [
      "ref-management",
      user.tenant_id,
      user.id,
      user.role,
      filters,
      offset,
    ],
    enabled: manager && tab === "manage",
    queryFn: ({ signal }) =>
      apiRequest<{
        items: Entry[];
        more: boolean;
        stats: {
          total: number;
          hires: number;
          direct: number;
          rewarded: number;
        };
      }>("/referrals/management/?offset=" + offset + "&" + filters, { signal }),
    retry: false,
    gcTime: 0,
    refetchInterval: 30000,
  });
  const management = list.isError ? undefined : list.data;
  function go(next: Tab) {
    setParams({ section: next });
    setFilters("");
    setExpanded(false);
    setOffset(0);
    setMessage("");
    setEditing(undefined);
    setError("");
  }
  async function act(
    work: () => Promise<unknown>,
    success: string,
    form?: HTMLFormElement,
  ) {
    if (busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await work();
      form?.reset();
      setEditing(undefined);
      setMessage(success);
      await query.refetch();
      if (tab === "manage") await list.refetch();
    } catch (e) {
      if (e instanceof ApiError && [404, 409].includes(e.status))
        await query.refetch();
      setError(
        e instanceof ApiError
          ? e.message
          : "عملیات انجام نشد. اتصال و اطلاعات ورودی را بررسی کنید.",
      );
    } finally {
      setBusy(false);
    }
  }
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget,
      data = new FormData(form);
    if (visible === "staff")
      return act(
        () => api("staff/", "POST", Object.fromEntries(data)),
        "دعوت برای ارسال ثبت شد.",
        form,
      );
    if (!/[1-9]/.test(String(data.get("amount")))) {
      setError("مبلغ باید بیشتر از صفر باشد.");
      return;
    }
    const terms = {
      amount: data.get("amount"),
      currency: String(data.get("currency")).toUpperCase(),
      probation_days: Number(data.get("days")),
    };
    return act(
      () =>
        editing
          ? api("policies/" + editing.id + "/", "PATCH", {
              ...terms,
              version: editing.version,
            })
          : api("policies/", "POST", {
              ...terms,
              job_id: data.get("job") || null,
              seniority: data.get("level") || null,
            }),
      "نسخهٔ سیاست ثبت شد.",
      form,
    );
  }
  function cancel(id: string) {
    if (confirm("دعوت لغو و اطلاعات در انتظار تأیید پاک شود؟"))
      void act(() => api("requests/" + id + "/", "DELETE"), "دعوت لغو شد.");
  }
  async function download(id: string) {
    const data = await api<{ pdf: string }>("management/" + id + "/resume/");
    const href = URL.createObjectURL(
      new Blob([Uint8Array.from(atob(data.pdf), (x) => x.charCodeAt(0))], {
        type: "application/pdf",
      }),
    );
    const a = document.createElement("a");
    a.href = href;
    a.download = "resume.pdf";
    a.click();
    setTimeout(() => URL.revokeObjectURL(href), 30000);
  }
  if (
    query.isError &&
    (!query.data ||
      (query.error instanceof ApiError &&
        [401, 403].includes(query.error.status)))
  )
    return (
      <div role="alert">
        دریافت اطلاعات ممکن نشد.{" "}
        <button className="source-link" onClick={() => query.refetch()}>
          تلاش مجدد
        </button>
      </div>
    );
  if (!query.data) return <p role="status">دریافت اطلاعات معرفی…</p>;
  const { jobs, me, employee, policies, links, people, decisions } = query.data;
  const tabs: Tab[] = [];
  if (manager) tabs.push("manage", "decisions", "policies");
  if (admin) tabs.push("staff");
  if (employee) tabs.push("jobs", "direct", "links", "history");
  if (manager || me.capabilities.length) tabs.push("rewards");
  if (manager || employee) tabs.push("board");
  const scope =
    user.id +
    ":" +
    user.tenant_id +
    ":" +
    user.role +
    ":" +
    me.capabilities.join(",");
  const visible = tabs.includes(tab) ? tab : tabs[0];
  const latest = editing && policies.find((p) => p.id === editing.id);
  const outdated =
    editing &&
    (!latest || latest.retired_at || latest.version !== editing.version);
  const entries = management?.items || [];
  const personal =
    employee &&
    (visible === "history" ||
      (visible === "rewards" &&
        !manager &&
        !me.capabilities.includes("finance")));
  const active = links.filter((l) => l.active);
  const options = jobs.map((j) => (
    <option key={j.id} value={j.id}>
      {j.title} {j.required_seniority}
    </option>
  ));
  return (
    <section
      dir="rtl"
      className={
        (manager || user.role === "Interviewer" ? "" : "editorial-shell ") +
        "ref-workspace mx-auto max-w-6xl space-y-6 py-6"
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">
            {user.role === "Finance" ? "مدیریت پاداش" : "معرفی کارکنان"}
          </h1>
          <p className="mt-1 text-sm text-muted">
            {manager
              ? "مدیریت معرفی‌ها، نسخه‌های پاداش و دسترسی سازمان"
              : user.role === "Finance"
                ? "بررسی پاداش‌ها و ثبت پرداخت تأییدشده"
                : "فرصت‌های همکاری و وضعیت معرفی‌های شما"}
          </p>
        </div>
        {!personal && (
          <button
            className="source-link"
            disabled={busy || query.isFetching}
            onClick={() => {
              void query.refetch();
              if (visible === "manage") void list.refetch();
            }}
          >
            تازه‌سازی
          </button>
        )}
      </div>
      {employee && visible === "links" && (
        <div className="ref-counts grid grid-cols-2 gap-3 md:grid-cols-4">
          {[
            ["لینک فعال", active.length],
            ["بازدید لینک", links.reduce((n, x) => n + x.clicks, 0)],
            [
              "ثبت‌نام تأییدشده",
              links.reduce((n, x) => n + x.registrations, 0),
            ],
            [
              "درخواست منتسب به لینک",
              links.reduce((n, x) => n + x.applications, 0),
            ],
          ].map(([title, count]) => (
            <div
              key={title}
              className="rounded-xl border border-rule bg-wash p-4"
            >
              <p className="text-sm text-muted">{title}</p>
              <strong className="mt-3 block text-2xl text-teal-800 dark:text-teal-300">
                {fa(Number(count))}
              </strong>
            </div>
          ))}
        </div>
      )}
      {!tabs.length && (
        <p role="status">
          مجوز فعالی ندارید. برای دریافت دسترسی با مدیر سازمان تماس بگیرید.
        </p>
      )}
      <nav
        aria-label="بخش‌های معرفی"
        className="ref-nav"
        hidden={tabs.length < 2}
      >
        {tabs.map((t) => (
          <button
            key={t}
            ref={t === visible ? revealSection : undefined}
            aria-pressed={t === visible}
            disabled={busy}
            className={visible === t ? "source-action" : "source-link"}
            onClick={() => go(t)}
          >
            {titles[t]}
          </button>
        ))}
      </nav>
      {query.isError && (
        <p role="alert">
          تازه‌سازی ناموفق بود. اطلاعات نمایش‌داده‌شده ممکن است قدیمی باشد.
        </p>
      )}
      {message && (
        <p
          role="status"
          className="rounded-lg bg-teal-50 p-3 text-teal-900 dark:bg-teal-950 dark:text-teal-200"
        >
          {message}
        </p>
      )}
      {error && (
        <p role="alert" className="text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
      <fieldset disabled={busy} className="min-w-0 space-y-4">
        {(visible === "jobs" ||
          visible === "links" ||
          visible === "direct") && (
          <Opportunities
            key={scope + visible}
            mode={visible}
            jobs={jobs}
            links={links}
            refresh={() => query.refetch()}
            closeDirect={() => go("jobs")}
          />
        )}
        {personal && (
          <PersonalReferrals
            key={scope + visible}
            scope={scope + user.role}
            rewards={visible === "rewards"}
            formatMoney={money}
            labels={names}
            refreshAccess={() => query.refetch()}
          />
        )}
        {visible === "manage" && (
          <section className="ra-stack" aria-label="مدیریت معرفی‌ها">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-bold text-lg">پرونده‌های معرفی</h2>
              <button
                type="button"
                className="source-link ra-toggle"
                aria-expanded={expanded}
                aria-controls="admin-filters"
                onClick={() => setExpanded(!expanded)}
              >
                {expanded
                  ? "بستن فیلترها"
                  : filters
                    ? "تغییر فیلتر فعال"
                    : "جست‌وجو و فیلتر"}
              </button>
            </div>
            <form
              id="admin-filters"
              className={"ra-filters " + (expanded ? "" : "ra-compact")}
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                const params = new URLSearchParams();
                f.forEach((v, k) => {
                  if (v) params.set(k, String(v));
                });
                setOffset(0);
                setFilters(params.toString());
                setExpanded(false);
              }}
              onReset={() => {
                setOffset(0);
                setFilters("");
              }}
            >
              <label>
                جست‌وجو
                <input
                  className="candidate-field"
                  name="search"
                  type="search"
                  maxLength={120}
                  placeholder="ایمیل معرف، شغل یا شناسه"
                />
              </label>
              <label>
                فرصت شغلی
                <select className="candidate-field" name="job">
                  <option value="">همهٔ شغل‌ها</option>
                  {options}
                </select>
              </label>
              <label>
                مرحله
                <select className="candidate-field" name="stage">
                  <option value="">همهٔ مراحل</option>
                  {[
                    "pending",
                    "accepted",
                    "declined",
                    "expired",
                    "revoked",
                    "attributed",
                    "applied",
                    "interview",
                    "offer",
                    "hired",
                    "rejected",
                    "void",
                  ].map((k) => (
                    <option key={k} value={k}>
                      {names[k]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                پاداش
                <select name="reward" className="candidate-field">
                  <option value="">همهٔ وضعیت‌ها</option>
                  <option value="none">بدون پاداش</option>
                  {["pending", "eligible", "approved", "paid", "cancelled"].map(
                    (k) => (
                      <option key={k} value={k}>
                        {names[k]}
                      </option>
                    ),
                  )}
                </select>
              </label>
              <label>
                از تاریخ (UTC)
                <ReferralDate name="start" />
              </label>
              <label>
                تا تاریخ (UTC)
                <ReferralDate name="end" />
              </label>
              <label>
                ترتیب
                <select name="sort" className="candidate-field">
                  <option value="recent">جدیدترین</option>
                  <option value="first">قدیمی‌ترین</option>
                  <option value="employee">معرف</option>
                  <option value="job">عنوان شغل</option>
                </select>
              </label>
              <div className="flex items-center gap-2">
                <button className="source-action">اعمال فیلتر</button>
                <button className="source-link" type="reset">
                  پاک کردن
                </button>
              </div>
            </form>
            {list.isError ? (
              <p role="alert">
                دریافت فهرست ممکن نشد. بازهٔ تاریخ و دسترسی را بررسی کنید.
              </p>
            ) : !management ? (
              <p role="status">در حال دریافت…</p>
            ) : (
              <>
                <dl className="ra-summary" aria-label="نتایج فیلترشده">
                  {Object.entries({
                    "دعوت مستقیم": management.stats.direct,
                    "معرفی ثبت‌شده":
                      management.stats.total - management.stats.direct,
                    استخدام: management.stats.hires,
                    "دارای پاداش": management.stats.rewarded,
                  }).map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd>{fa(v)}</dd>
                    </div>
                  ))}
                </dl>
                <p className="text-sm text-muted">
                  دعوت مستقیم و انتساب به درخواست شغلی دو رویداد جدا هستند.
                  تعدادها بر اساس فیلتر فعلی است.
                </p>
                {!entries.length ? (
                  empty
                ) : (
                  <div className="ra-panel">
                    <div aria-hidden className="ra-line ra-heading">
                      <span>شغل و معرف</span>
                      <span>تاریخ ثبت</span>
                      <span>مرحله</span>
                      <span>پاداش</span>
                    </div>
                    {entries.map((x) => (
                      <details className="ra-record" key={x.kind + x.id}>
                        <summary className="ra-line">
                          <span>
                            <strong>{x.title}</strong>
                            <small>
                              <bdi>{x.employee}</bdi>
                            </small>
                          </span>
                          <span>
                            {day(x.created_at)}
                            <small>
                              {x.kind === "direct" ? "دعوت مستقیم" : "انتساب"}
                            </small>
                          </span>
                          <span>{names[x.state] || "نامشخص"}</span>
                          <span>
                            {x.reward ? names[x.reward] : "بدون پاداش"}
                            {x.currency && x.amount && (
                              <small>
                                {money({
                                  currency: x.currency,
                                  amount: x.amount,
                                })}
                              </small>
                            )}
                          </span>
                        </summary>
                        <div className="ra-detail">
                          <p>
                            شناسهٔ رکورد <bdi>{x.id}</bdi>
                          </p>
                          {x.delivery && (
                            <p>ارسال دعوت · {names[x.delivery]}</p>
                          )}
                          {[x.progress, x.financial].map((events, i) =>
                            events?.length ? (
                              <div key={i}>
                                <h3>{i ? "مسیر پاداش" : "مسیر استخدام"}</h3>
                                <ol>
                                  {events.map((event, j) => (
                                    <li key={j}>
                                      {names[event.state]} ·{" "}
                                      {new Date(event.at).toLocaleString(
                                        "fa-IR",
                                      )}
                                    </li>
                                  ))}
                                </ol>
                              </div>
                            ) : null,
                          )}
                          {x.contact && (
                            <p>
                              ایمیل کارجو <bdi>{x.contact}</bdi>
                            </p>
                          )}
                          {x.candidate_name && (
                            <p>
                              نام اعلام‌شده توسط معرف{" "}
                              <bdi>{x.candidate_name}</bdi>
                            </p>
                          )}
                          {x.note && (
                            <p>
                              یادداشت معرف <bdi>{x.note}</bdi>
                            </p>
                          )}
                          {x.has_resume && (
                            <button
                              className="source-link"
                              onClick={() =>
                                act(
                                  () => download(x.id),
                                  "رزومه برای دانلود آماده شد.",
                                )
                              }
                            >
                              دریافت رزومه
                            </button>
                          )}
                          {x.state === "pending" && (
                            <button
                              className="source-link"
                              onClick={() => cancel(x.id)}
                            >
                              لغو دعوت
                            </button>
                          )}
                        </div>
                      </details>
                    ))}
                  </div>
                )}
                <span>
                  صفحهٔ {fa(1 + offset / 50)} از{" "}
                  {fa(Math.max(1, Math.ceil(management.stats.total / 50)))}
                </span>
              </>
            )}
          </section>
        )}
        {visible === "rewards" && !personal && (
          <ReferralRewards scope={scope} />
        )}
        {visible === "board" && <Board scope={scope} />}
        {visible === "decisions" && decisions && (
          <section className={box}>
            <h2 className="font-bold">نتیجهٔ بررسی معرفی در زمان درخواست</h2>
            <p className="text-muted">
              رد معرفی مانع بررسی درخواست شغلی نیست. هر ردیف به یک درخواست مربوط
              است.
            </p>
            {!decisions.items.length && empty}
            {decisions.items.map((d) => (
              <article className={row} key={d.application_id}>
                <div>
                  <h3 className="font-bold">{d.title}</h3>
                  <time dateTime={d.checked_at}>{day(d.checked_at)}</time>
                  <p className="text-xs break-all">
                    شناسهٔ درخواست <bdi>{d.application_id}</bdi>
                  </p>
                </div>
                <strong>{names[d.reason] || "نیازمند بررسی"}</strong>
                {d.state && <p>وضعیت فعلی · {names[d.state]}</p>}
                {d.milestones?.length && (
                  <details className="w-full">
                    <summary className="cursor-pointer">
                      تاریخچهٔ مراحل و ایمیل‌ها
                    </summary>
                    {d.milestones.map((m) => (
                      <p key={m.stage} className="py-2 text-sm">
                        {new Date(m.at).toLocaleString("fa-IR")} ·{" "}
                        {names[m.stage]} · ایمیل {names[m.email]}
                      </p>
                    ))}
                  </details>
                )}
                {d.competing && <span>چند ادعای معرفی</span>}
              </article>
            ))}
          </section>
        )}
        {["manage", "decisions"].includes(visible) && (
          <div className="flex gap-2">
            <button
              className="source-link"
              onClick={() => setOffset(offset - 50)}
              disabled={!offset}
            >
              قبلی
            </button>
            <button
              className="source-link"
              onClick={() => setOffset(offset + 50)}
              disabled={
                !(visible === "decisions" ? decisions?.more : management?.more)
              }
            >
              بعدی
            </button>
          </div>
        )}
        {visible === "policies" && (
          <>
            <form
              className={box}
              onSubmit={submit}
              key={editing ? editing.id + editing.version : "new"}
            >
              <h2 className="font-bold">
                {editing
                  ? "نسخهٔ جدید برای " + (editing.title || "سازمان")
                  : "سیاست جدید"}
              </h2>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {!editing && (
                  <>
                    <label className={label}>
                      شغل
                      <select name="job" className="candidate-field">
                        <option value="">تمام شغل‌ها</option>
                        {options}
                      </select>
                    </label>
                    <label className={label}>
                      ارشدیت اختیاری
                      <input
                        name="level"
                        maxLength={50}
                        list="levels"
                        className="candidate-field"
                      />
                      <datalist id="levels">
                        {Array.from(
                          new Set(jobs.map((j) => j.required_seniority)),
                        ).map((x) => x && <option key={x}>{x}</option>)}
                      </datalist>
                    </label>
                  </>
                )}
                <label className={label}>
                  مبلغ
                  <input
                    required
                    name="amount"
                    title="مبلغ مثبت با ارقام انگلیسی و حداکثر چهار رقم اعشار"
                    className="candidate-field"
                    inputMode="decimal"
                    pattern="[0-9]{1,18}([.][0-9]{1,4})?"
                    defaultValue={editing?.amount}
                  />
                </label>
                <label className={label}>
                  کد ارز
                  <input
                    required
                    name="currency"
                    title="کد سه‌حرفی مانند IRR یا USD"
                    maxLength={3}
                    dir="ltr"
                    className="candidate-field"
                    pattern="[a-zA-Z]{3}"
                    defaultValue={editing?.currency || "IRR"}
                  />
                </label>
                <label className={label}>
                  روزهای دورهٔ آزمایشی
                  <input
                    type="number"
                    min={0}
                    max={36500}
                    required
                    name="days"
                    className="candidate-field"
                    defaultValue={editing?.probation_days}
                  />
                </label>
              </div>
              <p className="text-sm text-muted">
                اولویت با شغل و ارشدیت دقیق، سپس شغل، ارشدیت و در پایان سیاست
                عمومی است. تغییر نسخه روی معرفی‌های قبلی اثر ندارد.
              </p>
              {editing && (
                <p className="ra-note">
                  نسخهٔ مبنا {fa(editing.version)} · {money(editing)} ·{" "}
                  {fa(editing.probation_days)} روز ·{" "}
                  {editing.seniority || "همهٔ سطوح"}؛ برای تغییر دامنه، سیاست
                  جدید بسازید.
                </p>
              )}
              {outdated && (
                <p role="alert">
                  نسخه تغییر کرده یا بایگانی شده است.{" "}
                  <button
                    type="button"
                    className="source-link"
                    onClick={() =>
                      setEditing(latest?.retired_at ? undefined : latest)
                    }
                  >
                    بازخوانی نسخهٔ فعلی
                  </button>
                </p>
              )}
              <button className="source-action" disabled={!!outdated}>
                {editing ? "ثبت نسخهٔ جدید" : "ثبت سیاست"}
              </button>
              {editing && (
                <button
                  type="button"
                  className="source-link"
                  onClick={() => setEditing(undefined)}
                >
                  انصراف
                </button>
              )}
            </form>
            {!policies.length && empty}
            {policies
              .filter((p, i) => policies[i - 1]?.id !== p.id)
              .map((p) => (
                <article key={p.id} className={box}>
                  <h3 className="font-bold">
                    {p.title || "تمام شغل‌ها"} · {p.seniority || "همهٔ سطوح"} ·{" "}
                    {p.retired_at ? "بایگانی" : "فعال"}
                  </h3>
                  <p>
                    {money(p)} · {fa(p.probation_days)} روز · نسخهٔ{" "}
                    {fa(p.version)}
                  </p>
                  <details>
                    <summary className="cursor-pointer">سوابق سیاست</summary>
                    {policies
                      .filter((x) => x.id === p.id)
                      .map((x, i, versions) => {
                        const prev = versions[i + 1];
                        return (
                          <div key={x.version} className="ra-compare">
                            {[prev,x].map(v=>v&&<div key={v.version} className="ra-note">
                              <strong>{v===prev?"نسخهٔ قبل":"نسخهٔ "+fa(v.version)}</strong> · {day(v.created_at)}
                              <p><bdi>{money(v)}</bdi></p>
                              <p>دورهٔ آزمایشی · {fa(v.probation_days)} روز</p>
                            </div>)}
                          </div>
                        );
                      })}
                  </details>
                  {!p.retired_at && (
                    <div className="flex gap-2">
                      <button
                        className="source-link"
                        onClick={() => {
                          setEditing(p);
                          window.scrollTo(0, 0);
                        }}
                      >
                        ویرایش
                      </button>
                      <button
                        className="source-link"
                        onClick={() =>
                          confirm("این سیاست بایگانی شود؟") &&
                          act(
                            () =>
                              api(
                                "policies/" + p.id + "/?version=" + p.version,
                                "DELETE",
                              ),
                            "سیاست بایگانی شد.",
                          )
                        }
                      >
                        بایگانی
                      </button>
                    </div>
                  )}
                </article>
              ))}
          </>
        )}
        {visible === "staff" && people && (
          <>
            <form onSubmit={submit} className={box}>
              <h2 className="font-bold">دعوت همکار جدید</h2>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className={label}>
                  ایمیل همکار
                  <input
                    type="email"
                    required
                    dir="ltr"
                    name="email"
                    className="candidate-field"
                  />
                </label>
                <label className={label}>
                  نقش
                  <select className="candidate-field" name="role">
                    <option value="Employee">کارمند</option>
                    <option value="Finance">امور مالی</option>
                  </select>
                </label>
              </div>
              <button className="source-action">دعوت همکار</button>
            </form>
            {people.invites.map((i) => (
              <div key={i.id} className={row}>
                <bdi>{i.email}</bdi>
                {names[i.kind]} · {names[i.delivery]}
                <button className="source-link" onClick={() => cancel(i.id)}>
                  لغو دعوت
                </button>
              </div>
            ))}
            <h2 className="font-bold">مجوزهای اعضای سازمان</h2>
            {people.users.map((u) => (
              <div className={row} key={u.id}>
                <div>
                  <bdi className="break-all">{u.email}</bdi>
                  <p className="text-muted">{names[u.role]}</p>
                  {u.id !== user.id && u.caps.includes("employee") && (
                    <details>
                      <summary className="cursor-pointer">
                        {u.phone_checked
                          ? "تغییر شمارهٔ تأییدشده"
                          : "ثبت شماره برای کنترل خودمعرفی"}
                      </summary>
                      <form
                        className="space-y-2 py-2"
                        onSubmit={(e) => {
                          e.preventDefault();
                          const form = e.currentTarget;
                          const phone = new FormData(form).get("phone");
                          act(
                            () =>
                              api("staff/" + u.id + "/phone/", "PUT", {
                                phone,
                                attested: true,
                              }),
                            "اثر انگشت شماره ثبت شد.",
                            form,
                          );
                        }}
                      >
                        <label className={label}>
                          شماره با کد کشور
                          <input
                            className="candidate-field"
                            dir="ltr"
                            type="tel"
                            name="phone"
                            required
                          />
                        </label>
                        <label className="block">
                          <input type="checkbox" required /> مالکیت شماره را
                          بررسی کرده‌ام.
                        </label>
                        <button className="source-action">ثبت شماره</button>
                      </form>
                    </details>
                  )}
                </div>
                <div className="flex gap-3">
                  {["employee", "finance"].map((c) => {
                    const on = u.caps.includes(c);
                    return (
                      <label key={c}>
                        <input
                          type="checkbox"
                          checked={on}
                          disabled={c === "finance" && !on && user.id === u.id}
                          onChange={() =>
                            confirm("مجوز این همکار تغییر کند؟") &&
                            act(
                              () =>
                                api("grants/", "PUT", {
                                  user_id: u.id,
                                  capability: c,
                                  enabled: !on,
                                }),
                              "مجوز به‌روز شد.",
                            )
                          }
                        />{" "}
                        {c === "finance" ? "مالی" : "معرفی"}
                      </label>
                    );
                  })}
                </div>
              </div>
            ))}
          </>
        )}
      </fieldset>
    </section>
  );
}
