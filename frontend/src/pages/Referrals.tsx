import { Inbox } from "lucide-react";
import { EmptyState, PdfPicker } from "../components/WorkspaceUI";
import { useSearchParams } from "react-router-dom";
import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../services/apiClient";
import { useAppSelector } from "../store/hooks";
import ReferralRewards, { Board } from "./ReferralRewards";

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
  seniority?: string;
  retired_at?: string;
};
type Link = {
  id: string;
  code: string;
  job_id: string;
  title: string;
  active: boolean;
  clicks: number;
  registrations: number;
  applications: number;
};
type Entry = {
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
  has_resume?: boolean;
};
type Reward = Terms & {
  id: string;
  employee_id: string;
  state: string;
  due_at: string;
};
type Me = {
  capabilities: string[];
  history: Entry[];
  rewards: Reward[];
  history_more: boolean;
  rewards_more: boolean;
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
const money = (t: Terms) => {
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
const empty = <EmptyState icon={Inbox} title="هنوز موردی در این بخش ثبت نشده است."/>;

export default function Referrals() {
  const user = useAppSelector((s) => s.auth.user)!;
  const manager = ["Admin", "HR_Manager"].includes(user.role);
  const admin = user.role === "Admin";
  const [params,setParams]=useSearchParams();
  const tab=(params.get("section") ?? (manager ? "manage" : user.role==="Finance"?"rewards":"jobs")) as Tab;
  const [offset, setOffset] = useState(0);
  const [job, setJob] = useState("");
  const [editing, setEditing] = useState<Policy>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("");
  const query = useQuery({
    queryKey: ["referrals", user.id, user.tenant_id, offset],
    refetchInterval: 30000,
    retry: false,
    refetchOnWindowFocus: true,
    queryFn: async () => {
      const me = await api<Me>("me/?offset=" + offset);
      const employee = me.capabilities.includes("employee");
      const [jobs, links, policies, people, management, decisions] =
        await Promise.all([
          employee || manager ? api<Job[]>("jobs/") : [],
          employee ? api<Link[]>("links/") : [],
          manager ? api<Policy[]>("policies/") : [],
          admin ? api<People>("staff/") : undefined,
          manager
            ? api<{ items: Entry[]; more: boolean }>(
                "management/?offset=" + offset,
              )
            : undefined,
          manager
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
        management,
        employee,
        decisions,
      };
    },
  });
  function go(next: Tab) {
    setParams({section:next});
    setOffset(0);
    setFilter("");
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
    } catch (e) {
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
    if (visible === "direct") {
      const file = data.get("resume");
      if (file instanceof File && !file.name) data.delete("resume");
      return act(
        () => api("submit/", "POST", data),
        "معرفی در انتظار تأیید کارجو است.",
        form,
      );
    }
    if (visible === "staff")
      return act(
        () => api("staff/", "POST", Object.fromEntries(data)),
        "دعوت برای ارسال ثبت شد.",
        form,
      );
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
  if (query.isError)
    return (
      <div role="alert">
        دریافت اطلاعات ممکن نشد.{" "}
        <button className="source-link" onClick={() => query.refetch()}>
          تلاش مجدد
        </button>
      </div>
    );
  if (!query.data) return <p role="status">دریافت اطلاعات معرفی…</p>;
  const { jobs, me, employee, policies, links, people, management, decisions } =
    query.data;
  const tabs: Tab[] = [];
  if (manager) tabs.push("manage", "decisions", "policies");
  if (admin) tabs.push("staff");
  if (employee) tabs.push("jobs", "direct", "links", "history");
  if (manager || me.capabilities.length) tabs.push("rewards");
  if (manager || employee) tabs.push("board");
  const scope =
    user.id + ":" + user.tenant_id + ":" + me.capabilities.join(",");
  const visible = tabs.includes(tab) ? tab : tabs[0];
  const entries = visible === "manage" ? management?.items || [] : me.history;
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
          <h1 className="text-2xl font-bold">{user.role==="Finance"?"مدیریت پاداش": "معرفی کارکنان"}</h1>
          <p className="mt-1 text-sm text-muted">
            {manager
              ? "مدیریت معرفی‌ها، نسخه‌های پاداش و دسترسی سازمان"
              : user.role==="Finance"?"بررسی پاداش‌ها و ثبت پرداخت تأییدشده":"فرصت‌های همکاری و وضعیت معرفی‌های شما"}
          </p>
        </div>
        <button
          className="source-link"
          disabled={busy || query.isFetching}
          onClick={() => query.refetch()}
        >
          تازه‌سازی
        </button>
      </div>
      {employee && (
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
      <nav aria-label="بخش‌های معرفی" className="ref-nav" hidden={tabs.length<2}>
        {tabs.map((t) => (
          <button
            key={t}
            aria-pressed={t === visible}
            disabled={busy}
            className={visible === t ? "source-action" : "source-link"}
            onClick={() => go(t)}
          >
            {titles[t]}
          </button>
        ))}
      </nav>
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
        {visible === "jobs" && (
          <>
            <input
              type="search"
              aria-label="جست‌وجوی شغل"
              className="candidate-field"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="جست‌وجوی فرصت‌های شغلی"
            />
            <div className="grid gap-4 md:grid-cols-2">
              {jobs
                .filter((j) =>
                  j.title.toLowerCase().includes(filter.toLowerCase()),
                )
                .map((j) => (
                  <article className={box} key={j.id}>
                    <h2 className="text-lg font-bold">{j.title}</h2>
                    <p>{j.required_seniority}</p>
                    <p className="text-sm text-muted">
                      {j.amount
                        ? money(j) +
                          " • " +
                          fa(j.probation_days) +
                          " روز دورهٔ آزمایشی"
                        : "پاداش تعیین نشده است"}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <button
                        className="source-action"
                        onClick={() => {
                          setJob(j.id);
                          go("direct");
                        }}
                      >
                        معرفی مستقیم
                      </button>
                      {active.some((l) => l.job_id === j.id) ? (
                        <button
                          className="source-link"
                          onClick={() => go("links")}
                        >
                          مشاهدهٔ لینک
                        </button>
                      ) : (
                        <button
                          className="source-link"
                          onClick={() =>
                            act(async () => {
                              await api("links/", "POST", { job_id: j.id });
                              go("links");
                            }, "لینک آمادهٔ اشتراک است.")
                          }
                        >
                          ساخت لینک
                        </button>
                      )}
                    </div>
                  </article>
                ))}
            </div>
            {!jobs.some((j) =>
              j.title.toLowerCase().includes(filter.toLowerCase()),
            ) && empty}
          </>
        )}
        {visible === "links" && (
          <>
            <p className="text-sm text-muted">
              هر بار باز شدن معتبر یک بازدید است. فقط حساب جدید تأییدشده و
              درخواست دارای انتساب قطعی، جداگانه شمرده می‌شوند.
            </p>
            {!links.length && empty}
            {links.map((l) => {
              const url = location.origin + "/#ref=" + l.code;
              return (
                <article className={box} key={l.id}>
                  <h2 className="font-bold">
                    {l.title} • {l.active ? "فعال" : "غیرفعال"}
                  </h2>
                  <p>
                    بازدید {fa(l.clicks)} · ثبت‌نام {fa(l.registrations)} ·
                    درخواست {fa(l.applications)}
                  </p>
                  {l.active && (
                    <>
                      <input
                        aria-label="نشانی معرفی"
                        className="candidate-field"
                        readOnly
                        dir="ltr"
                        value={url}
                        onFocus={(e) => e.target.select()}
                      />
                      <div className="flex flex-wrap gap-2">
                        <button
                          className="source-action"
                          onClick={() =>
                            act(
                              () => navigator.clipboard.writeText(url),
                              "نشانی کپی شد.",
                            )
                          }
                        >
                          کپی لینک
                        </button>
                        <button
                          className="source-link"
                          onClick={() =>
                            confirm("لینک و دعوت‌های باز آن غیرفعال شوند؟") &&
                            act(
                              () => api("links/" + l.id + "/", "DELETE"),
                              "لینک لغو شد.",
                            )
                          }
                        >
                          لغو لینک
                        </button>
                      </div>
                    </>
                  )}
                </article>
              );
            })}
          </>
        )}
        {visible === "direct" &&
          (jobs.length ? (
            <form className={box + " max-w-2xl"} onSubmit={submit}>
              <label className={label}>
                فرصت شغلی
                <select
                  className="candidate-field"
                  name="job_id"
                  required
                  defaultValue={job}
                >
                  <option value="">انتخاب کنید</option>
                  {options}
                </select>
              </label>
              <label className={label}>
                ایمیل کارجو
                <input
                  className="candidate-field"
                  type="email"
                  name="email"
                  required
                  dir="ltr"
                />
              </label>
              <PdfPicker label="رزومهٔ اختیاری (پی‌دی‌اف تا ۳ مگابایت)" name="resume" mb={3}/>
              <label className="block">
                <input
                  type="checkbox"
                  required
                  name="permission"
                  value="true"
                />{" "}
                برای ارسال اطلاعات و دعوت به این شغل از کارجو اجازه گرفته‌ام.
              </label>
              <p className="text-sm text-muted">
                پیش از تأیید کارجو، رزومه در اختیار منابع انسانی قرار نمی‌گیرد.
                دعوت تا ۷۲ ساعت معتبر است.
              </p>
              <button className="source-action">ارسال معرفی</button>
            </form>
          ) : (
            empty
          ))}
        {(visible === "history" || visible === "manage") && (
          <div>
            {!entries.length && empty}
            {entries.map((x) => (
              <div className={row} key={x.id}>
                <div>
                  <strong>{x.title}</strong>
                  {x.notices?.map((n) => (
                    <div
                      key={n.id}
                      className="my-2 rounded-lg border border-rule p-3 text-sm"
                    >
                      <p className={n.is_read ? "text-muted" : "font-bold"}>
                        {n.content}
                      </p>
                      <time dateTime={n.created_at}>
                        {new Date(n.created_at).toLocaleString("fa-IR")}
                      </time>
                      {!n.is_read && (
                        <button
                          className="source-link mx-2"
                          onClick={() =>
                            act(
                              () => api("notices/" + n.id + "/read/", "PUT"),
                              "اعلان خوانده شد.",
                            )
                          }
                        >
                          علامت‌گذاری به‌عنوان خوانده‌شده
                        </button>
                      )}
                    </div>
                  ))}
                  {x.contact && (
                    <p className="break-all">
                      ایمیل کارجو <bdi>{x.contact}</bdi>
                    </p>
                  )}
                  <p className="text-sm text-muted">
                    {x.employee && <bdi>{x.employee} · </bdi>}
                    {day(x.created_at)} ·{" "}
                    {x.kind === "direct" ? "مستقیم" : "انتساب قطعی"} ·{" "}
                    <bdi>{x.id.slice(0, 8)}</bdi>
                  </p>
                </div>
                <span>
                  {names[x.state]}{" "}
                  {x.delivery && x.state === "pending"
                    ? "· " + names[x.delivery]
                    : ""}
                </span>
                {x.state === "pending" && (
                  <button className="source-link" onClick={() => cancel(x.id)}>
                    لغو دعوت
                  </button>
                )}
                {x.has_resume && (
                  <button
                    className="source-link"
                    onClick={() =>
                      act(() => download(x.id), "رزومه برای دانلود آماده شد.")
                    }
                  >
                    دریافت رزومه
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
        {visible === "rewards" && <ReferralRewards scope={scope} />}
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
        {["manage", "decisions", "history"].includes(visible) && (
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
                !(visible === "decisions"
                  ? decisions?.more
                  : visible === "manage"
                    ? management?.more
                    : visible === "history"
                      ? me.history_more
                      : me.rewards_more)
              }
            >
              بعدی
            </button>
          </div>
        )}
        {visible === "policies" && (
          <>
            <form className={box} onSubmit={submit} key={editing?.id || "new"}>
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
              <button className="source-action">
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
                      .map((x) => (
                        <p key={x.version}>
                          نسخهٔ {fa(x.version)} · {money(x)} ·{" "}
                          {fa(x.probation_days)} روز
                        </p>
                      ))}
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
