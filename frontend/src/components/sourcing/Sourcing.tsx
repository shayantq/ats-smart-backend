import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAppSelector } from "../../store/hooks";
import { apiRequest } from "../../services/apiClient";
import { active, base, importJob, integration, methods, pools, states, submit } from "../../services/sourcingApi";
import type { Connection, ImportJob, ImportPage, Pool } from "../../services/sourcingApi";
import ConflictReview, { labels } from "./ConflictReview";

const statusNames: Record<string, string> = {
  connected: "متصل", expired: "منقضی شده", disconnected: "قطع", revoked: "مجوز لغو شده",
};
const result: Record<string, string> = {
  "#sourcing-denied": "مجوز اتصال صادر نشد.", "#sourcing-failed": "اتصال به لینکدین ناموفق بود.",
};
const message = (e: unknown) => e instanceof Error ? e.message : "درخواست ناموفق بود.";

function Workspace({ pool, scope, connected }: { pool: string; scope: string; connected: boolean }) {
  const cache = useQueryClient();
  const [kind, setKind] = useState("pdf");
  const [input, setInput] = useState<File | string | null>(null);
  const [id, setId] = useState("");
  const [own, setOwn] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [before, setBefore] = useState("");
  const [notice, setNotice] = useState("");
  const prefix = ["sourcing", scope, pool];
  const recent = useQuery({
    queryKey: [...prefix, "recent", before],
    queryFn: () => apiRequest<ImportPage>(base + "?pool_id=" + pool + (before ? "&before=" + before : "")),
    refetchInterval: q => q.state.data?.items.some(j => active(j.state)) ? 4000 : false,
  });
  const detail = useQuery({
    queryKey: [...prefix, "detail", id], enabled: !!id,
    queryFn: () => importJob(id + "/"), retry: false, gcTime: 0,
    refetchInterval: q => active(q.state.data?.state ?? "") ? 2200 : false,
  });
  const job = detail.data;
  async function run(action: () => Promise<ImportJob | undefined>, sent = false) {
    setBusy(true); setError(""); setNotice("");
    try {
      const updated = await action();
      if (updated) {
        cache.setQueryData([...prefix, "detail", updated.job_id], updated);
        setId(updated.job_id);
        if (sent) { setOwn(updated.job_id); setBefore(""); }
        else if (updated.state === "completed") setNotice("پرونده مشابهی پیدا نشد.");
      } else {
        await detail.refetch();
      }
      await cache.invalidateQueries({ queryKey: [...prefix, "recent"] });
      void cache.invalidateQueries({ queryKey: ["analytics", "sources"] });
    } catch (e) {
      setError(message(e));
      if (id) void detail.refetch();
    } finally { setBusy(false); }
  }
  const send = () => run(() => submit(pool, kind, input), true);
  return <div className="grid min-w-0 items-start gap-5 lg:grid-cols-[minmax(17rem,2fr)_3fr]">
    <div className="source-box">
      <h3 className="font-bold">ورود پروفایل لینکدین</h3>
      <label className="grid gap-2">روش ورود
        <select className="candidate-field" value={kind} disabled={busy} onChange={e => {
          setKind(e.target.value); setInput(null); setOwn(""); setError("");
        }}>
          {Object.entries(methods).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
        </select>
      </label>
      {kind === "pdf" ? <label className="grid gap-2">فایل پروفایل لینکدین تا ۵ مگابایت
        <input type="file" className="candidate-field" accept="application/pdf,.pdf" disabled={busy}
          onChange={e => { setInput(e.target.files?.[0] ?? null); setOwn(""); }} />
      </label> : kind === "json" ? <label className="grid gap-2">داده پروفایل با قالب JSON
        <textarea dir="ltr" spellCheck={false} rows={6} disabled={busy} className="candidate-field font-mono"
          value={typeof input === "string" ? input : ""}
          onChange={e => { setInput(e.target.value); setOwn(""); }} />
        <span className="text-xs text-muted">فقط شیء پروفایل، شامل فیلدهایی مانند <bdi>full_name</bdi> و <bdi>skills</bdi></span>
      </label> : <p>{connected ? "تنها اطلاعات مجاز حساب شخصی متصل وارد می‌شود." : "ابتدا به لینکدین متصل شوید."}</p>}
      <p className="text-sm text-muted">فقط اطلاعاتی را وارد کنید که اجازه پردازش آن را دارید. ورود پروفایل به معنی دریافت رضایت کارجو نیست.</p>
      <button className="source-action" disabled={busy || (kind === "api" ? !connected : !input)}
        onClick={send}>{busy ? "در حال انجام…" : "ثبت پروفایل"}</button>
    </div>
    <div className="min-w-0 space-y-5">
      {error && <p role="alert" className="text-red-700 dark:text-red-300">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {id && <div className="source-box">
        <div className="flex items-center justify-between gap-2">
          <h3 className="font-bold">پیگیری ورود <bdi>{id.slice(0, 8)}</bdi></h3>
          <button className="source-link" onClick={() => void detail.refetch()}>به‌روزرسانی</button>
        </div>
        {detail.isError ? <p role="alert">{message(detail.error)}</p> : !job ? <p role="status">در حال دریافت…</p> : <>
          <p role="status">{states[job.state]} · {methods[job.kind]} · {job.attempts.toLocaleString("fa-IR")} تلاش</p>
          {active(job.state) && <>
            <progress className="w-full accent-teal-700" aria-label="پردازش ورودی" />
            {job.can_cancel && <button disabled={busy} className="source-link" onClick={() => run(async () => {
              await apiRequest(base + id + "/cancel/", { method: "POST" }); setNotice("پردازش لغو شد."); return undefined;
            })}>لغو پردازش</button>}
          </>}
          {job.state === "failed" && <>
            <p>{job.error_code === "invalid_document" ? "فایل خوانا نیست. از نسخه متنی پروفایل استفاده کنید." :
              "پردازش کامل نشد. برای تلاش مجدد ورودی را دوباره ارسال کنید."}</p>
            {own === id && <button className="source-link" disabled={busy || (kind === "api" && !connected)}
              onClick={send}>تلاش مجدد</button>}
          </>}
          {["completed", "conflict", "merged"].includes(job.state) &&
            <p className="text-sm text-muted">رضایت ورودی در انتظار تأیید است. مقادیر خصوصی پنهان هستند.</p>}
          {(job.preview || job.merge?.fields) && <div className="flex flex-wrap gap-2">
            {(job.preview?.fields ?? job.merge?.fields ?? []).map(k => <span className="rounded-full bg-wash px-3 py-1" key={k}>
              {labels[k]} {job.preview?.counts[k]?.toLocaleString("fa-IR")}
            </span>)}
          </div>}
          {job.state === "completed" && <button className="source-link" disabled={busy}
            onClick={() => run(() => importJob(id + "/review/", "POST"))}>بررسی دوباره موارد مشابه</button>}
          {job.conflict && <ConflictReview key={job.conflict.revision} busy={busy} conflict={job.conflict}
            confirm={data => run(async () => {
              await apiRequest("/candidates/merge/", { method: "POST", body: JSON.stringify({ job_id: id, ...data }) });
              return undefined;
            })} />}
        </>}
      </div>}
      <div className="source-box">
        <div className="flex items-center justify-between"><h3 className="font-bold">ورودی‌های اخیر استخر</h3>
          <button className="source-link" onClick={() => void recent.refetch()}>تازه‌سازی فهرست</button>
        </div>
        {recent.isError ? <p role="alert">{message(recent.error)}</p> : recent.isLoading ? <p role="status">در حال دریافت…</p> :
          !recent.data?.items.length ? <p>ورودی فعالی در این استخر وجود ندارد.</p> :
          recent.data.items.map(j => <button key={j.job_id} disabled={busy} aria-pressed={id === j.job_id}
            className="flex w-full flex-wrap justify-between gap-2 border-t border-rule py-3 text-start hover:bg-wash aria-pressed:bg-wash"
            onClick={() => { setId(j.job_id); setError(""); setNotice(""); }}>
            <span>{methods[j.kind]} · <bdi>{j.job_id.slice(0, 8)}</bdi></span>
            <time className="text-muted">{new Date(j.created_at).toLocaleString("fa-IR")}</time>
            <span>{states[j.state]}</span>
          </button>)}
        {before && <button className="source-link" onClick={() => setBefore("")}>جدیدترین</button>}
        {recent.data?.next && <button className="source-link" onClick={() => setBefore(recent.data?.next || "")}>قدیمی‌تر</button>}
      </div>
    </div>
  </div>;
}

export default function Sourcing() {
  const viewer = useAppSelector(s => s.auth.user);
  const scope = viewer?.tenant_id + "/" + viewer?.id;
  const [selected, setSelected] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(result[location.hash] ?? "");
  const [profile, setProfile] = useState<{name?: string; first_name?: string; last_name?: string; email?: string}>();
  const list = useQuery({ queryKey: ["pools", scope], queryFn: () => pools() });
  const connection = useQuery({ queryKey: ["linkedin", scope], queryFn: () => apiRequest<Connection>(integration + "status/") });
  const current = connection.data;
  const pool = selected || list.data?.[0]?.id;
  async function change(action: string) {
    setBusy(true); setError(""); setProfile(undefined);
    try {
      if (action === "pool") {
        const created = await apiRequest<Pool>("/talent-pools/", { method: "POST", body: JSON.stringify({ name: name.trim() }) });
        await list.refetch(); setSelected(created.id); setName("");
      } else if (action === "preview") {
        setProfile(await apiRequest(integration + "profile/"));
      } else if (action === "connect") {
        await apiRequest(integration + "connect/?mode=browser");
        location.assign("/api/v1/integrations/linkedin/launch/");
      } else {
        await apiRequest(integration + action + "/", { method: action === "disconnect" ? "DELETE" : "POST" });
        await connection.refetch();
      }
    } catch (e) { setError(message(e)); void connection.refetch(); } finally { setBusy(false); }
  }
  return <section className="space-y-6 text-sm text-ink" dir="rtl">
    <div className="source-box">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div><h2 className="text-lg font-bold">اتصال شخصی لینکدین</h2>
          <p role="status">{current ? statusNames[current.status] ?? "نیازمند اتصال مجدد" :
            connection.isError ? "وضعیت اتصال در دسترس نیست" : "در حال بررسی…"}
            {current?.expires_at && " · انقضا " + new Date(current.expires_at).toLocaleString("fa-IR")}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {current?.configured && current.status === "connected" && <button className="source-link" disabled={busy}
            onClick={() => profile ? setProfile(undefined) : change("preview")}>
            {profile ? "پنهان کردن پروفایل" : "پیش‌نمایش حساب من"}</button>}
          {current?.configured && <button disabled={busy} className="source-action" onClick={() => change("connect")}>
            {current.status === "disconnected" ? "اتصال به لینکدین" : "اتصال مجدد"}</button>}
          {current?.refresh_available && current.configured && <button className="source-link" disabled={busy}
            onClick={() => change("refresh")}>تمدید دسترسی</button>}
          {current && current.status !== "disconnected" && <button className="source-link" disabled={busy}
            onClick={() => change("disconnect")}>قطع اتصال</button>}
          <button className="source-link" disabled={connection.isFetching} onClick={() => void connection.refetch()}>بررسی وضعیت</button>
        </div>
      </div>
      {current && !current.configured && <p className="text-muted">اتصال سرویس روی سرور تنظیم نشده است. ورود با فایل و داده ساختاریافته فعال است.</p>}
      {current?.status === "connected" && profile && <div role="status" className="rounded-lg bg-wash p-4">
        <p>{profile.name || [profile.first_name, profile.last_name].filter(Boolean).join(" ") || "نام در دسترس نیست"}</p>
        <bdi>{profile.email || "ایمیل در دسترس نیست"}</bdi>
        <p>این پیش‌نمایش فقط برای صاحب حساب است و در استخر ذخیره نشده است.</p>
      </div>}
    </div>
    {error && <p role="alert">{error}</p>}
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid min-w-0 flex-1 gap-2">استخر مقصد
        <select className="candidate-field" disabled={!list.data?.length} value={pool || ""} onChange={e => setSelected(e.target.value)}>
          {!list.data?.length && <option value="">{list.isLoading ? "در حال دریافت…" : "استخر فعال ندارید"}</option>}
          {list.data?.map(p => <option value={p.id} key={p.id}>{p.name}</option>)}
        </select>
      </label>
      <form className="flex flex-wrap items-end gap-2" onSubmit={e => { e.preventDefault(); void change("pool"); }}>
        <label className="grid gap-2">نام استخر جدید<input className="candidate-field" value={name}
          onChange={e => setName(e.target.value)} required /></label>
        <button className="source-link" disabled={busy || !name.trim()}>ساخت استخر</button>
      </form>
    </div>
    {list.isError && <p role="alert">فهرست استخرها دریافت نشد. <button onClick={() => void list.refetch()}>تلاش مجدد</button></p>}
    {pool && <Workspace key={pool} pool={pool} scope={scope} connected={!!current?.configured && current.status === "connected"} />}
  </section>;
}
