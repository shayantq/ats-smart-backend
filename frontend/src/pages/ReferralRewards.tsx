import { WalletCards } from "lucide-react";
import { EmptyState } from "../components/WorkspaceUI";
import { useState, useRef, useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../services/apiClient";

type Money = { amount: string; currency: string };
type Action = {
  operation_id: string;
  action: string;
  reason?: string;
  at: string;
  actor: string;
};
type Reward = Money & {
  referral_id: string;
  own: boolean;
  state: string;
  employee_id?: string;
  employee?: string;
  application_id?: string;
  action_count: number;
  checking: boolean;
  ready: boolean;
  approved_by_me: boolean;
  hired_at: string;
  due_at: string;
  reference?: string;
  history: { state: string; at: string }[];
  actions?: Action[];
};
type Data = {
  items: Reward[];
  more: boolean;
  manager: boolean;
  finance: boolean;
  totals: { state: string; count: number; total: string; currency: string }[];
};
type Score = {
  own: boolean;
  employee_id?: string;
  employee?: string;
  position: number;
  hires: number;
  referrals: number;
  closed: number;
  volume: number;
  hired: number;
};
const label: Record<string, string> = {
  pending: "دورهٔ آزمایشی",
  eligible: "واجد شرایط",
  approved: "تأیید شده",
  paid: "پرداخت ثبت شده",
  cancelled: "لغو شده",
  confirm: "تأیید تداوم اشتغال و پایان دوره",
  terminated: "ثبت قطع همکاری",
  disputed: "ثبت مغایرت",
  reconciled: "تأیید تطبیق",
};
const command = {
  ...label,
  approved: "تأیید پاداش",
  paid: "ثبت پرداخت",
  cancelled: "لغو پاداش",
} as Record<string, string>;
const stamp = (x: string) => new Date(x).toLocaleString("fa-IR");
const fa = (n: number) => n.toLocaleString("fa-IR");
const box = "source-box min-w-0 space-y-3 break-words bg-[var(--surface)]";
function Cash({ amount, currency }: Money) {
  const [whole, fraction] = amount.split(".");
  return (
    <bdi>
      {BigInt(whole).toLocaleString("fa-IR")}
      {fraction
        ? "٫" + fraction.replace(/\d/g, (c) => "۰۱۲۳۴۵۶۷۸۹"[+c])
        : ""}{" "}
      {currency}
    </bdi>
  );
}
export function ReferralDate({ name }: { name: "start" | "end" }) {
  const field = useRef<HTMLInputElement>(null);
  const [iso, setIso] = useState("");
  useEffect(() => {
    const form = field.current?.form;
    const clear = () => setIso("");
    form?.addEventListener("reset", clear);
    return () => form?.removeEventListener("reset", clear);
  }, []);
  return (
    <>
      <input ref={field} name={name} className="candidate-field" type="date" dir="ltr"
        onChange={(event) => setIso(event.currentTarget.value)} />
      <small aria-live="polite">
        {iso ? new Date(iso + "T00:00:00Z").toLocaleDateString("fa-IR-u-ca-persian", {
          timeZone: "UTC", dateStyle: "long",
        }) : "ورود تاریخ میلادی"}
      </small>
    </>
  );
}

export function Board({ scope }: { scope: string }) {
  const [dates, setDates] = useState("");
  const q = useQuery({
    queryKey: ["ref-board", scope, dates],
    queryFn: ({ signal }) =>
      apiRequest<Score[]>("/referrals/leaderboard/?" + dates, { signal }),
    gcTime: 0,
    refetchInterval: 30000,
    retry: false,
  });
  const rows = q.data || [];
  return (
    <section className={box}>
      <h2 className="text-lg font-bold">نتیجهٔ معرفی‌های سازمان</h2>
      <form
        className="ra-filters"
        onSubmit={(e) => {
          e.preventDefault();
          const params = new URLSearchParams();
          new FormData(e.currentTarget).forEach((v, k) => {
            if (v) params.set(k, String(v));
          });
          setDates(params.toString());
        }}
        onReset={() => setDates("")}
      >
        <label>
          معرفی از (UTC)
          <ReferralDate name="start" />
        </label>
        <label>
          تا پایان (UTC)
          <ReferralDate name="end" />
        </label>
        <button className="source-action">نمایش رتبه‌ها</button>
        <button type="reset" className="source-link">
          همهٔ دوره‌ها
        </button>
      </form>
      <p className="text-sm text-muted">
        ملاک بازه، تاریخ معرفی است. رتبه بر پایهٔ تعداد استخدام و سپس تعداد
        معرفی معتبر است. رتبه‌های مساوی مشترک‌اند. ده رتبهٔ برتر و جایگاه شما
        نمایش داده می‌شود.
      </p>
      {q.isPending ? (
        <p role="status">در حال دریافت…</p>
      ) : q.isError ? (
        <button className="source-link" onClick={() => q.refetch()}>
          بازه و اتصال را بررسی کنید · تلاش دوباره
        </button>
      ) : !rows.length ? (
        <p>هنوز معرفی معتبری ثبت نشده است.</p>
      ) : (
        <>
          <p className="font-bold">
            {fa(rows[0].volume)} معرفی معتبر · {fa(rows[0].hired)} استخدام · نرخ
            تبدیل {fa((100 * rows[0].hired) / rows[0].volume)}٪
          </p>
          <div
            className="overflow-auto"
            role="region"
            aria-label="جدول رتبه‌بندی معرفی"
            tabIndex={0}
          >
            <table className="ra-board w-full text-right text-sm">
              <caption className="sr-only">
                رتبه‌بندی بر پایهٔ استخدام و معرفی معتبر
              </caption>
              <thead>
                <tr>
                  {[
                    "رتبه",
                    "معرف",
                    "معرفی معتبر",
                    "استخدام",
                    "پایان بدون استخدام",
                    "در جریان",
                    "نرخ استخدام",
                  ].map((t) => (
                    <th key={t} scope="col" className="p-3">
                      {t}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr
                    key={i}
                    className={
                      "border-t border-rule " + (r.own ? "font-bold" : "")
                    }
                  >
                    <td data-label="رتبه" className="p-3">
                      {fa(r.position)}
                    </td>
                    <td data-label="معرف">
                      {r.own
                        ? "شما"
                        : r.employee || r.employee_id?.slice(0, 8) || "همکار"}
                    </td>
                    <td data-label="معرفی معتبر">{fa(r.referrals)}</td>
                    <td data-label="استخدام">{fa(r.hires)}</td>
                    <td data-label="پایان بدون استخدام">{fa(r.closed)}</td>
                    <td data-label="در جریان">
                      {fa(r.referrals - r.hires - r.closed)}
                    </td>
                    <td data-label="نرخ استخدام">
                      {fa((100 * r.hires) / r.referrals)}٪
                      <meter
                        aria-label="نسبت استخدام به معرفی معتبر"
                        min={0}
                        max={r.referrals}
                        value={r.hires}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export default function ReferralRewards({ scope }: { scope: string }) {
  const [state, filter] = useState(""),
    [page, setPage] = useState(0),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const client = useQueryClient();
  type Review = {
    r: Reward;
    status: string;
    payload: Record<string, FormDataEntryValue>;
    op: string;
    form: HTMLFormElement;
  };
  const [review, setReview] = useState<Review>();
  const [uncertain, setUncertain] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  function prepare(r: Reward, status: string, form: HTMLFormElement) {
    setReview({
      r,
      status,
      form,
      payload: Object.fromEntries(new FormData(form)),
      op: crypto.randomUUID(),
    });
    setError("");
    setNotice("");
    dialog.current?.showModal();
  }
  const query = useQuery({
    queryKey: ["ref-rewards", scope, state, page],
    gcTime: 0,
    queryFn: ({ signal }) =>
      apiRequest<Data>(
        "/referrals/rewards/?offset=" +
          page * 50 +
          (state ? "&state=" + state : ""),
        { signal },
      ),
    refetchInterval: (q) =>
      q.state.data?.items.some((r) => r.checking) ? 5000 : 30000,
    retry: false,
  });
  const data = query.data;
  async function submit() {
    if (!review || busy) return;
    const { r, status, payload, op, form } = review;
    setBusy(true);
    setError("");
    try {
      let recorded = false;
      if (uncertain) {
        const latest = await query.refetch({ throwOnError: true });
        const item = latest.data?.items.find(
          (x) => x.referral_id === r.referral_id,
        );
        recorded = !!item?.actions?.some((a) => a.operation_id === op);
        if (
          item &&
          !recorded &&
          (item.state !== r.state || item.action_count !== r.action_count)
        )
          throw new ApiError(
            "پرونده تغییر کرده است. سوابق را بررسی کنید.",
            409,
          );
      }
      if (!recorded)
        await apiRequest("/referrals/" + r.referral_id + "/reward-status/", {
          method: "PUT",
          body: JSON.stringify({
            ...payload,
            status,
            confirmed: true,
            operation_id: op,
            expected_state: r.state,
            expected_actions: r.action_count,
          }),
        });
      form.reset();
      dialog.current?.close();
      setReview(undefined);
      setUncertain(false);
      setNotice(
        status === "confirm"
          ? "تأیید اشتغال ثبت شد. نتیجهٔ بررسی خودکار نمایش داده می‌شود."
          : "عملیات ثبت شد.",
      );
      await Promise.all(
        ["ref-rewards", "ref-management", "personal-referrals"].map((prefix) =>
          client.invalidateQueries({ queryKey: [prefix] }),
        ),
      );
    } catch (e) {
      if (
        e instanceof ApiError &&
        e.status >= 400 &&
        e.status < 500 &&
        e.status !== 408
      ) {
        setError(e.message);
        setUncertain(false);
        setReview(undefined);
        dialog.current?.close();
        await query.refetch();
      } else {
        setUncertain(true);
        setError(
          "نتیجه نامشخص است. ابتدا سوابق را بررسی می‌کنیم و در صورت نیاز فقط همین درخواست را تکرار می‌کنیم.",
        );
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="space-y-4">
      <dialog
        className="ra-dialog"
        aria-labelledby="ra-review"
        ref={dialog}
        onCancel={(e) => {
          if (busy) e.preventDefault();
        }}
        onClose={() => {
          if (uncertain)
            setError(
              "نتیجه قطعی نیست. پیش از اقدام جدید سوابق را بازخوانی کنید.",
            );
          setReview(undefined);
          setUncertain(false);
        }}
      >
        {review && (
          <>
            <h2 id="ra-review" className="text-xl font-bold">
              مرور نهایی · {command[review.status]}
            </h2>
            <p>
              معرف <bdi>{review.r.employee}</bdi> · معرفی{" "}
              <bdi>{review.r.referral_id.slice(0, 8)}</bdi>
            </p>
            <strong>
              <Cash {...review.r} />
            </strong>
            {review.status === "paid" && (
              <p>فقط ثبت سند است و وجهی منتقل نمی‌شود.</p>
            )}
            <p>
              <bdi>
                {String(
                  review.payload.reference || review.payload.reason || "",
                )}
              </bdi>
            </p>
            {error && <p role="alert">{error}</p>}
            <div className="flex flex-wrap gap-3">
              <button
                disabled={busy}
                onClick={() => dialog.current?.close()}
                className="source-link"
              >
                بازگشت
              </button>
              <button
                disabled={busy}
                onClick={() => void submit()}
                className="source-action"
              >
                {busy
                  ? "در حال بررسی…"
                  : uncertain
                    ? "بررسی و تکرار امن"
                    : review.status === "paid"
                      ? "ثبت پرداخت انجام‌شده"
                      : "تأیید و ثبت"}
              </button>
            </div>
          </>
        )}
      </dialog>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label>
          وضعیت پاداش
          <select
            className="candidate-field"
            value={state}
            onChange={(e) => {
              filter(e.target.value);
              setPage(0);
            }}
          >
            <option value="">همهٔ وضعیت‌ها</option>
            {["pending", "eligible", "approved", "paid", "cancelled"].map(
              (x) => (
                <option key={x} value={x}>
                  {label[x]}
                </option>
              ),
            )}
          </select>
        </label>
        <button className="source-link" onClick={() => query.refetch()}>
          به‌روزرسانی پاداش‌ها
        </button>
      </div>
      {notice && <p role="status">{notice}</p>}
      {error && !review && (
        <p role="alert">
          {uncertain ? "نتیجه هنوز قطعی نیست. سوابق را بازخوانی کنید." : error}
        </p>
      )}
      {query.isError ? (
        <p role="alert">دریافت پاداش‌ها ناموفق بود. دوباره تلاش کنید.</p>
      ) : !data ? (
        <p role="status">دریافت سوابق…</p>
      ) : (
        <>
          <h2 className="font-bold">
            گزارش مالی {data.manager || data.finance ? "سازمان" : "من"} · همهٔ
            وضعیت‌ها به تفکیک ارز
          </h2>
          <p className="text-sm text-muted">
            برای دیدن صف هر وضعیت در همهٔ ارزها، مبلغ آن را انتخاب کنید.
          </p>
          <div className="ra-totals">
            {data.totals.map((t) => (
              <button
                type="button"
                key={t.currency + t.state}
                aria-pressed={state === t.state}
                onClick={() => {
                  filter(t.state);
                  setPage(0);
                }}
              >
                <p>
                  {label[t.state]} · {fa(t.count)} مورد
                </p>
                <strong className="text-xl">
                  <Cash amount={t.total} currency={t.currency} />
                </strong>
              </button>
            ))}
          </div>
          {!data.items.length && (
            <EmptyState
              icon={WalletCards}
              title="پاداشی با این وضعیت پیدا نشد."
            >
              {state ? (
                <button
                  className="ui-button"
                  onClick={() => {
                    filter("");
                    setPage(0);
                  }}
                >
                  نمایش همه وضعیت‌ها
                </button>
              ) : (
                <p>
                  با ثبت پاداش، مبلغ و وضعیت آن در این بخش نمایش داده می‌شود.
                </p>
              )}
            </EmptyState>
          )}
          {data.items.map((r) => {
            const actions: string[] = [];
            if (!r.own && data.manager) {
              if (r.state === "pending" && r.ready && !r.checking)
                actions.push("confirm");
              if (r.state === "eligible") actions.push("approved");
              if (["pending", "eligible", "approved"].includes(r.state))
                actions.push("terminated", "cancelled");
            }
            if (!r.own && data.finance) {
              if (r.state === "approved" && !r.approved_by_me)
                actions.push("paid");
              if (r.state === "paid") {
                const last = r.actions?.find((x) =>
                  ["disputed", "reconciled"].includes(x.action),
                )?.action;
                if (last !== "disputed") actions.push("disputed");
                if (last !== "reconciled") actions.push("reconciled");
              }
            }
            return (
              <article className={box+" ra-finance"} key={r.referral_id}>
                <div className="flex flex-wrap justify-between gap-3">
                  <h3 className="font-bold">
                    معرفی <bdi>{r.referral_id.slice(0, 8)}</bdi> ·{" "}
                    {label[r.state]}
                  </h3>
                  <strong>
                    <Cash {...r} />
                  </strong>
                </div>
                <div className="ra-facts"><p>
                  استخدام {stamp(r.hired_at)} · سررسید {stamp(r.due_at)}
                </p>
                {r.employee_id && (
                  <p>
                    معرف{" "}
                    <bdi className="break-all">
                      {r.employee || r.employee_id}
                    </bdi>
                  </p>
                )}
                {r.application_id && (
                  <details><summary>درخواست شغلی · <bdi>{r.application_id.slice(0,8)}</bdi></summary><bdi>{r.application_id}</bdi></details>
                )}
                {r.reference && (
                  <p>
                    مرجع پرداخت <bdi className="break-all">{r.reference}</bdi>
                  </p>
                )}
                {r.state === "pending" && (
                  <p>
                    {r.checking
                      ? "در صف احراز شرایط"
                      : r.ready
                        ? "منتظر تأیید منابع انسانی"
                        : "دورهٔ آزمایشی در جریان است"}
                  </p>
                )}
                {r.state === "paid" && data.finance && (
                  <p className="ra-note">
                    آخرین بررسی ·{" "}
                    {command[
                      r.actions?.find((a) =>
                        ["disputed", "reconciled"].includes(a.action),
                      )?.action || ""
                    ] || "هنوز بررسی نشده"}
                  </p>
                )}
                <details><summary>شناسه‌های کامل</summary><p>معرفی · <bdi>{r.referral_id}</bdi></p><p>معرف · <bdi>{r.employee_id}</bdi></p></details>
                </div>
                <details className="ra-trace">
                  <summary className="cursor-pointer">سوابق و تطبیق</summary>
                  {r.history.map((h) => (
                    <p key={h.state}>
                      {stamp(h.at)} · {label[h.state]}
                    </p>
                  ))}
                  {r.actions?.map((a, i) => (
                    <p key={i}>
                      {stamp(a.at)} · {command[a.action]} ·{" "}
                      <bdi>{a.actor.slice(0, 8)}</bdi> {a.reason}
                    </p>
                  ))}
                </details>
                <div className="space-y-2">
                  {actions.map((x) => (
                    <details
                      key={x}
                      className="rounded-lg border border-rule p-3"
                    >
                      <summary className="cursor-pointer font-bold">
                        {command[x]}
                      </summary>
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          prepare(r, x, e.currentTarget);
                        }}
                        className="mt-3 space-y-3"
                      >
                        {x === "paid" ? (
                          <label>
                            شناسهٔ مرجع پرداخت انجام‌شده
                            <input autoComplete="off"
                              required
                              name="reference"
                              pattern={String.raw`[a-zA-Z0-9][a-zA-Z0-9._\/\-]{3,127}`}
                              title="۴ تا ۱۲۸ نویسه، شروع با حرف انگلیسی یا عدد و ادامه با حروف انگلیسی، عدد، نقطه، ممیز، زیرخط یا خط تیره"
                              dir="ltr"
                              minLength={4}
                              maxLength={128}
                              className="candidate-field"
                            />
                          </label>
                        ) : (
                          !["confirm", "approved"].includes(x) && (
                            <label>
                              دلیل یا سند بررسی
                              <input
                                name="reason"
                                required
                                minLength={3}
                                maxLength={300}
                                className="candidate-field"
                              />
                            </label>
                          )
                        )}
                        <label className="block">
                          <input type="checkbox" required />{" "}
                          {x === "paid"
                            ? "پرداخت با مبلغ و ارز نمایش‌داده‌شده انجام شده است. این ثبت پول منتقل نمی‌کند."
                            : x === "confirm"
                              ? "اشتغال مستمر و اتمام موفق دوره را بررسی کرده‌ام."
                              : "مدارک را بررسی کرده‌ام و این تصمیم را تأیید می‌کنم."}
                        </label>
                        <button disabled={busy} className="source-action">
                          ثبت نهایی
                        </button>
                      </form>
                    </details>
                  ))}
                </div>
              </article>
            );
          })}
          <div className="flex gap-4">
            <button
              className="source-link"
              disabled={!page}
              onClick={() => setPage(page - 1)}
            >
              قبلی
            </button>
            <button
              className="source-link"
              disabled={!data.more}
              onClick={() => setPage(page + 1)}
            >
              بعدی
            </button>
          </div>
        </>
      )}
    </section>
  );
}
