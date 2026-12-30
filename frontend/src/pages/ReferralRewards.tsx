import { WalletCards } from "lucide-react";
import { EmptyState } from "../components/WorkspaceUI";
import { useState, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../services/apiClient";

type Money = { amount: string; currency: string };
type Action = { action: string; reason?: string; at: string; actor: string };
type Reward = Money & {
  referral_id: string;
  own: boolean;
  state: string;
  employee_id?: string;
  application_id?: string;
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
export function Board({ scope }: { scope: string }) {
  const q = useQuery({
    queryKey: ["ref-board", scope],
    queryFn: () => apiRequest<Score[]>("/referrals/leaderboard/"),
    retry: false,
  });
  const rows = q.data || [];
  return (
    <section className={box}>
      <h2 className="text-lg font-bold">نتیجهٔ معرفی‌های سازمان</h2>
      <p>
        همهٔ دوره‌ها · رتبه بر پایهٔ تعداد استخدام و سپس تعداد معرفی معتبر است.
        رتبه‌های مساوی مشترک‌اند. ده رتبهٔ برتر و جایگاه شما نمایش داده می‌شود.
      </p>
      {q.isPending ? (
        <p role="status">در حال دریافت…</p>
      ) : q.isError ? (
        <button className="source-link" onClick={() => q.refetch()}>
          تلاش دوباره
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
            <table className="w-full text-right text-sm">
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
                    <td className="p-3">{fa(r.position)}</td>
                    <td>
                      {r.own ? "شما" : r.employee_id?.slice(0, 8) || "همکار"}
                    </td>
                    <td>{fa(r.referrals)}</td>
                    <td>{fa(r.hires)}</td>
                    <td>{fa(r.closed)}</td>
                    <td>{fa(r.referrals - r.hires - r.closed)}</td>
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
  const attempts = useRef(new Map<string, string>());
  const query = useQuery({
    queryKey: ["ref-rewards", scope, state, page],
    queryFn: () =>
      apiRequest<Data>(
        "/referrals/rewards/?offset=" +
          page * 50 +
          (state ? "&state=" + state : ""),
      ),
    refetchInterval: (q) =>
      q.state.data?.items.some((r) => r.checking) ? 5000 : 30000,
    retry: false,
  });
  const data = query.data;
  async function submit(r: Reward, status: string, form: HTMLFormElement) {
    if (busy) return;
    const payload = Object.fromEntries(new FormData(form));
    const key = JSON.stringify([r.referral_id, status, payload]);
    const op = attempts.current.get(key) || crypto.randomUUID();
    attempts.current.set(key, op);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/referrals/" + r.referral_id + "/reward-status/", {
        method: "PUT",
        body: JSON.stringify({
          ...payload,
          status,
          confirmed: true,
          operation_id: op,
        }),
      });
      attempts.current.delete(key);
      form.reset();
      setNotice(
        status === "confirm"
          ? "تأیید اشتغال ثبت شد. نتیجهٔ بررسی خودکار نمایش داده می‌شود."
          : "عملیات ثبت شد.",
      );
      await query.refetch();
    } catch (e) {
      setError(
        e instanceof ApiError
          ? e.message
          : "پاسخ قطعی دریافت نشد. وضعیت را تازه کنید و پیش از تکرار بررسی کنید.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="space-y-4">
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
      {error && <p role="alert">{error}</p>}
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
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {data.totals.map((t) => (
              <div key={t.currency + t.state} className={box}>
                <p>
                  {label[t.state]} · {fa(t.count)} مورد
                </p>
                <strong className="text-xl">
                  <Cash amount={t.total} currency={t.currency} />
                </strong>
              </div>
            ))}
          </div>
          {!data.items.length && (
            <EmptyState icon={WalletCards} title="پاداشی با این وضعیت پیدا نشد.">{state?<button className="ui-button" onClick={()=>{filter("");setPage(0)}}>نمایش همه وضعیت‌ها</button>:<p>با ثبت پاداش، مبلغ و وضعیت آن در این بخش نمایش داده می‌شود.</p>}</EmptyState>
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
              <article className={box} key={r.referral_id}>
                <div className="flex flex-wrap justify-between gap-3">
                  <h3 className="font-bold">
                    معرفی <bdi>{r.referral_id.slice(0, 8)}</bdi> ·{" "}
                    {label[r.state]}
                  </h3>
                  <strong>
                    <Cash {...r} />
                  </strong>
                </div>
                <p>
                  استخدام {stamp(r.hired_at)} · سررسید {stamp(r.due_at)}
                </p>
                {r.employee_id && (
                  <p>
                    معرف <bdi className="break-all">{r.employee_id}</bdi>
                  </p>
                )}
                {r.application_id && (
                  <p>
                    درخواست شغلی{" "}
                    <bdi className="break-all">{r.application_id}</bdi>
                  </p>
                )}
                {r.reference && (
                  <p>
                    مرجع پرداخت <bdi>{r.reference}</bdi>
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
                <details>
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
                          void submit(r, x, e.currentTarget);
                        }}
                        className="mt-3 space-y-3"
                      >
                        {x === "paid" ? (
                          <label>
                            شناسهٔ مرجع پرداخت انجام‌شده
                            <input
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
