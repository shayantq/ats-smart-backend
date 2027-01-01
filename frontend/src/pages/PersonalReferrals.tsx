import { useEffect, useState, useRef, Fragment } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, RefreshCw, Search, Bell, CheckCheck } from "lucide-react";
import { apiRequest, ApiError } from "../services/apiClient";
import "./personal-referrals.css";

type Amount = { amount: string; currency: string };
type Total = Amount & { state: string; count: number };
type Summary = {
  direct: number;
  registrations: number;
  applications: number;
  hires: number;
  clicks: number;
  totals: Total[] | null;
};
type Milestone = {
  kind: string;
  at: string;
  notice?: string;
  read?: boolean;
  notified_at?: string;
};
type Item = {
  id: string;
  title: string;
  kind: string;
  state: string;
  delivery: string | null;
  created_at: string;
  answered_at: string | null;
  registered: boolean;
  events: Milestone[] | null;
  reward: string | null;
  amount: string | null;
  currency: string | null;
  confirmed_at: string | null;
  paid_at: string | null;
  days: number;
  due_at: string | null;
  hired_at: string | null;
  eligible_at: string | null;
};
type Props = {
  scope: string;
  rewards: boolean;
  formatMoney: (x: Amount) => string;
  labels: Record<string, string>;
  refreshAccess: () => unknown;
};
const stages = [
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
];
const states = ["pending", "eligible", "approved", "paid", "cancelled"];
const rewardLabel: Record<string, string> = {
  pending: "در انتظار احراز",
  eligible: "واجد شرایط",
  approved: "تأیید شده",
  paid: "پرداخت ثبت شده",
  cancelled: "لغو شده",
};
const source: Record<string, string> = {
  direct: "معرفی مستقیم",
  link: "لینک معرفی",
  referral: "معرفی ثبت‌شده",
};
const date = new Intl.DateTimeFormat("fa-IR", {
  day: "numeric",
  month: "short",
  year: "numeric",
});
const time = new Intl.DateTimeFormat("fa-IR", {
  hour: "2-digit",
  minute: "2-digit",
});
const fa = (n: number) => n.toLocaleString("fa-IR");
const at = (s: string) =>
  date.format(new Date(s)) + "، " + time.format(new Date(s));
const forbidden = (e: unknown) =>
  e instanceof ApiError && [401, 403].includes(e.status);
const initial = { kind: "", stage: "", reward: "", sort: "newest", q: "" };
const policy = {
  retry: false,
  staleTime: 15000,
  refetchInterval: 30000,
  refetchOnWindowFocus: "always" as const,
  gcTime: 0,
};
function probation(x: Item) {
  if (!x.due_at) return "";
  if (x.reward === "cancelled") return "پاداش لغو شده است";
  if (x.eligible_at) return "پایان دوره و تداوم اشتغال تأیید شد";
  if (x.confirmed_at) return "اشتغال تأیید شد، در انتظار بررسی سامانه";
  return x.days > 0
    ? fa(x.days) + " روز تا سررسید"
    : "در انتظار تأیید اشتغال و پایان دوره";
}

export default function PersonalReferrals({
  scope,
  rewards,
  formatMoney,
  labels,
  refreshAccess,
}: Props) {
  const client = useQueryClient();
  const root = ["personal-referrals", scope];
  const [input, setInput] = useState("");
  const [showFilters,setShowFilters]=useState(false);
  const [filters, setFilters] = useState(initial);
  const [pages, setPages] = useState([""]);
  const [open, setOpen] = useState("");
  const title = useRef<HTMLHeadingElement>(null);
  function reset() {
    setPages([""]);
    setOpen("");
  }
  useEffect(() => {
    if (input.trim() === filters.q) return;
    const timer = setTimeout(() => {
      setFilters((f) => ({ ...f, q: input.trim() }));
      reset();
    }, 300);
    return () => clearTimeout(timer);
  }, [input, filters.q]);
  const summary = useQuery({
    ...policy,
    queryKey: [...root, "summary", rewards],
    refetchOnMount: "always",
    queryFn: ({ signal }) =>
      apiRequest<Summary>("/referrals/personal/summary/", { signal }),
  });
  const params = new URLSearchParams({
    sort: filters.sort,
    rewards_only: String(rewards),
  });
  for (const [k, v] of Object.entries(filters)) if (v) params.set(k, v);
  const cursor = pages[pages.length - 1];
  if (cursor) params.set("cursor", cursor);
  const page = useQuery({
    ...policy,
    queryKey: [...root, "history", params.toString()],
    queryFn: ({ signal }) =>
      apiRequest<{ items: Item[]; next: string | null }>(
        "/referrals/personal/history/?" + params,
        { signal },
      ),
  });
  const mutation = useMutation({
    retry: false,
    mutationFn: ({ id, read }: { id: string; read: boolean }) =>
      apiRequest(
        read
          ? "/referrals/notices/" + id + "/read/"
          : "/referrals/requests/" + id + "/",
        { method: read ? "PUT" : "DELETE" },
      ),
    onSettled: () =>
      client.invalidateQueries({ queryKey: [...root, "history"] }),
  });
  const denied = [summary.error, page.error, mutation.error].some(forbidden);
  useEffect(() => {
    if (denied) {
      void client.cancelQueries({ queryKey: ["personal-referrals", scope] });
      client.removeQueries({ queryKey: ["personal-referrals", scope] });
      void refreshAccess();
    }
  }, [denied, scope, client]);
  if (denied) return <p role="alert">دسترسی به معرفی‌های شخصی فعال نیست.</p>;
  const data = summary.data;
  const totals = data?.totals ?? [];
  const changing = filters.q !== input.trim();
  const loading = page.isPending || changing;
  const busy = summary.isFetching || page.isFetching;
  const rows = page.data?.items ?? [];
  const next = page.data?.next;
  function change(key: keyof typeof initial, value: string) {
    setFilters({ ...filters, [key]: value });
    reset();
  }
  function select(
    key: "stage" | "reward" | "kind" | "sort",
    label: string,
    options: string[],
    names: Record<string, string>,
  ) {
    return (
      <select
        name={key}
        aria-label={label}
        value={filters[key]}
        onChange={(e) => change(key, e.target.value)}
      >
        {key !== "sort" && <option value="">{label}</option>}
        {options.map((s) => (
          <option key={s} value={s}>
            {names[s]}
          </option>
        ))}
      </select>
    );
  }
  function go(path: string[]) {
    setOpen("");
    setPages(path);
    title.current?.focus();
  }
  return (
    <section className="pr-ledger" aria-label="گزارش شخصی معرفی">
      <header>
        <h2>{rewards ? "پاداش‌های من" : "معرفی‌های من"}</h2>
        <button
          className="source-link"
          disabled={busy}
          onClick={() => {
            void client.invalidateQueries({ queryKey: root });
            void refreshAccess();
          }}
        >
          <RefreshCw aria-hidden size={16} />
          تازه‌سازی
        </button>
      </header>
      {(summary.isError ||
        page.isError ||
        summary.isPaused ||
        page.isPaused) && (
        <p role="alert">
          دریافت آخرین اطلاعات ممکن نشد. داده‌های قبلی ممکن است قدیمی باشند.
          دوباره تازه‌سازی کنید.
        </p>
      )}
      {summary.isPending && <p role="status">دریافت آمار…</p>}
      {data && (
        <>
          {!rewards && (
            <dl className="pr-stats">
              {(
                [
                  ["معرفی مستقیم", data.direct],
                  ["بازدید لینک", data.clicks],
                  ["ثبت‌نام تأییدشده", data.registrations],
                  ["درخواست منتسب", data.applications],
                  ["استخدام موفق", data.hires],
                ] as const
              ).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{fa(v)}</dd>
                </div>
              ))}
            </dl>
          )}
          <section className="pr-totals">
            <h3>
              پاداش به تفکیک ارز <small>همهٔ سوابق من، مستقل از فیلترها</small>
            </h3>
            {!totals.length ? (
              <p>هنوز پاداشی ثبت نشده است.</p>
            ) : (
              Array.from(new Set(totals.map((t) => t.currency))).map(
                (currency) => (
                  <div className="pr-currency" key={currency}>
                    <bdi>{currency}</bdi>
                    {states.map((s) => {
                      const t = totals.find(
                        (t) => t.currency === currency && t.state === s,
                      );
                      return (
                        <div key={s}>
                          <span>
                            {rewardLabel[s]} {t && "(" + fa(t.count) + ")"}
                          </span>
                          <strong data-tone={s}>
                            <bdi>
                              {
                                formatMoney(
                                  t ?? { amount: "0", currency },
                                ).split(" ")[0]
                              }
                            </bdi>
                          </strong>
                        </div>
                      );
                    })}
                  </div>
                ),
              )
            )}
          </section>
        </>
      )}
      <section className="pr-list">
        <h3 ref={title} tabIndex={-1}>
          {rewards ? "سوابق پاداش و پرداخت" : "سابقهٔ معرفی‌ها"}
          <small aria-live="polite">
            صفحهٔ {fa(pages.length)}
            {page.dataUpdatedAt > 0 &&
              " · آخرین دریافت " + time.format(page.dataUpdatedAt)}
          </small>
        </h3>
        <button type="button" className="source-link ra-toggle" aria-expanded={showFilters} aria-controls="personal-filters" onClick={()=>setShowFilters(!showFilters)}>{showFilters?"جمع کردن فیلترها":"جست‌وجو و فیلتر"}</button>
        <div id="personal-filters" className={"pr-filters "+(showFilters?"":"ra-compact")}>
          <label>
            <Search size={17} aria-hidden />
            <input
              type="search"
              name="referral-search"
              aria-label="جست‌وجوی عنوان شغل یا کد پیگیری"
              placeholder="عنوان شغل یا کد پیگیری…"
              autoComplete="off"
              maxLength={100}
              value={input}
              onChange={(e) => setInput(e.target.value)}
            />
          </label>
          {select("kind", "همهٔ روش‌ها", Object.keys(source), source)}
          {!rewards && select("stage", "همهٔ مراحل", stages, labels)}
          {select("reward", "همهٔ پاداش‌ها", states, rewardLabel)}
          {select("sort", "ترتیب ثبت", ["newest", "oldest"], {
            newest: "جدیدترین",
            oldest: "قدیمی‌ترین",
          })}
        </div>
        {mutation.isError && (
          <p role="alert">تغییر ثبت نشد. وضعیت فعلی را بررسی کنید.</p>
        )}
        {mutation.isSuccess && (
          <p role="status">
            {mutation.variables.read ? "اعلان خوانده شد." : "دعوت لغو شد."}
          </p>
        )}
        {loading ? (
          <p role="status">دریافت سوابق…</p>
        ) : !page.data ? null : !rows.length ? (
          <div className="pr-empty" role="status">
            موردی برای نمایش وجود ندارد.{" "}
            <button
              className="source-link"
              onClick={() => {
                setInput("");
                setFilters(initial);
                reset();
              }}
            >
              نمایش همه از ابتدا
            </button>
          </div>
        ) : (
          <table>
            <caption className="sr-only">وضعیت و جزئیات معرفی‌های من</caption>
            <thead>
              <tr>
                {[
                  "موقعیت شغلی",
                  "تاریخ ثبت",
                  "مرحلهٔ جذب",
                  "پاداش",
                  "جزئیات",
                ].map((s) => (
                  <th scope="col" key={s}>
                    {s}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((x) => {
                const expanded = x.id === open;
                const code = x.id.slice(0, 8);
                const events = x.events ?? [];
                const notices = events.filter((e) => e.notice);
                const unread = notices.filter((e) => !e.read).length;
                const milestones = [
                  { at: x.created_at, text: source[x.kind] },
                  ...(x.answered_at
                    ? [
                        {
                          at: x.answered_at,
                          text:
                            x.state === "declined"
                              ? "رد دعوت"
                              : x.registered
                                ? "تأیید معرفی و ثبت‌نام"
                                : "تأیید معرفی",
                        },
                      ]
                    : []),
                  ...events.map((e) => ({
                    at: e.at,
                    text: rewardLabel[e.kind] ?? labels[e.kind],
                  })),
                  ...(x.confirmed_at
                    ? [
                        {
                          at: x.confirmed_at,
                          text: "تأیید تداوم اشتغال و پایان دوره",
                        },
                      ]
                    : []),
                ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
                return (
                  <Fragment key={x.id}>
                    <tr className="pr-row" data-open={expanded}>
                      <th scope="row">
                        <strong>{x.title}</strong>
                        <small>
                          {source[x.kind]} · <bdi>{code}</bdi>
                        </small>
                      </th>
                      <td>
                        <time dateTime={x.created_at}>
                          {date.format(new Date(x.created_at))}
                        </time>
                      </td>
                      <td>
                        <span className="pr-stage" data-tone={x.state}>
                          {labels[x.state]}
                        </span>
                        {x.delivery && x.state === "pending" && (
                          <small>{labels[x.delivery]}</small>
                        )}
                      </td>
                      <td>
                        {x.reward && x.amount && x.currency ? (
                          <>
                            <strong>
                              <bdi>
                                {formatMoney({
                                  amount: x.amount,
                                  currency: x.currency,
                                })}
                              </bdi>
                            </strong>
                            <small data-tone={x.reward}>
                              {rewardLabel[x.reward]}
                            </small>
                            {x.reward === "pending" && (
                              <small>{probation(x)}</small>
                            )}
                          </>
                        ) : (
                          "ثبت نشده"
                        )}
                      </td>
                      <td>
                        <button
                          className="source-link"
                          aria-expanded={expanded}
                          aria-controls={
                            expanded ? "detail-" + x.id : undefined
                          }
                          onClick={() => {
                            mutation.reset();
                            setOpen(expanded ? "" : x.id);
                          }}
                        >
                          جزئیات
                          {unread > 0 && (
                            <>
                              <Bell aria-hidden size={15} />
                              <span>
                                {fa(unread)}
                                <span className="sr-only">
                                  {" "}
                                  اعلان خوانده‌نشده
                                </span>
                              </span>
                            </>
                          )}
                          <span className="sr-only">
                            {" "}
                            {x.title} {code}
                          </span>
                          <ChevronDown size={16} aria-hidden />
                        </button>
                      </td>
                    </tr>
                    {expanded && (
                      <tr>
                        <td
                          colSpan={5}
                          id={"detail-" + x.id}
                          className="pr-expanded"
                        >
                          <div className="pr-detail">
                            <section>
                              <h4>مسیر معرفی</h4>
                              <ol>
                                {milestones.map((e, i) => (
                                  <li key={i}>
                                    {e.text}
                                    <time dateTime={e.at}>{at(e.at)}</time>
                                  </li>
                                ))}
                              </ol>
                              {x.state === "pending" && x.kind === "direct" && (
                                <button
                                  className="source-link"
                                  disabled={mutation.isPending}
                                  onClick={() => {
                                    if (
                                      confirm(
                                        "دعوت لغو و اطلاعات در انتظار تأیید پاک شود؟",
                                      )
                                    )
                                      mutation.mutate({
                                        id: x.id,
                                        read: false,
                                      });
                                  }}
                                >
                                  لغو دعوت
                                </button>
                              )}
                            </section>
                            <section>
                              <h4>دورهٔ آزمایشی و پرداخت</h4>
                              {x.due_at ? (
                                <>
                                  <p>{probation(x)}</p>
                                  <p>سررسید دوره · {at(x.due_at)}</p>
                                  {x.paid_at && (
                                    <p>ثبت پرداخت · {at(x.paid_at)}</p>
                                  )}
                                </>
                              ) : (
                                <p>دورهٔ آزمایشی ثبت نشده است.</p>
                              )}
                              <h4>اعلان‌های این معرفی</h4>
                              {!notices.length && <p>اعلانی ثبت نشده است.</p>}
                              {notices.map((e) => (
                                <div className="pr-notice" key={e.notice}>
                                  <span>
                                    {rewardLabel[e.kind] ?? labels[e.kind]}
                                    {e.notified_at && (
                                      <small>{at(e.notified_at)}</small>
                                    )}
                                  </span>
                                  {e.read ? (
                                    <small>خوانده شد</small>
                                  ) : (
                                    <button
                                      className="source-link"
                                      disabled={mutation.isPending}
                                      onClick={() =>
                                        mutation.mutate({
                                          id: e.notice!,
                                          read: true,
                                        })
                                      }
                                    >
                                      <CheckCheck size={15} aria-hidden />
                                      خواندم
                                    </button>
                                  )}
                                </div>
                              ))}
                            </section>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
        <footer>
          <button
            className="source-link"
            disabled={busy || changing || pages.length === 1}
            onClick={() => go(pages.slice(0, -1))}
          >
            صفحهٔ قبل
          </button>
          <button
            className="source-link"
            disabled={busy || changing || !next}
            onClick={() => next && go([...pages, next])}
          >
            صفحهٔ بعد
          </button>
        </footer>
      </section>
    </section>
  );
}
