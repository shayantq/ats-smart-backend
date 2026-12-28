import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";

type Invitation = { id: string; state: string; created_at: string; expires_at: string };
type Person = {
  candidate_id: string | null; sourced_id: string | null; name: string; rank: number; score: number;
  can_invite: boolean; invitation: Invitation | null;
  evidence: { reasons: string[]; missing_skills: string[]; matched_skills: string[]; semantic_bonus?: number };
};
type Report = { status: string; revision: string; items: Person[]; invitations: Invitation[] };
const labels: Record<string,string> = {
  queued: "در صف ارسال", sending: "در حال ارسال", sent: "پذیرفته‌شده توسط سرویس ایمیل",
  accepted: "دعوت پذیرفته شد", rejected: "دعوت رد شد", invalid: "نامعتبر", failed: "ارسال ناموفق",
  expired: "منقضی", uncertain: "وضعیت ارسال نامشخص", blocked: "توقف دعوت‌ها",
  processing: "در حال تطبیق رزومه‌ها…", retrying: "در انتظار تلاش مجدد", not_started: "این آگهی هنوز ارزیابی نشده است.",
};
const panel = "rounded-2xl border border-rule bg-surface p-5 shadow-sm";
const primary = "rounded-lg bg-blue-700 px-4 py-2 text-white hover:bg-blue-800 disabled:opacity-50";
export default function SuggestedTalent({ jobId, scope }: { jobId: string; scope: string }) {
  const base = "/jobs/" + jobId + "/";
  const [selected, setSelected] = useState<Person>();
  const [notice,setNotice] = useState("");
  const report = useQuery({
    queryKey: ["suggested-talent",scope,jobId], enabled: Boolean(jobId),
    queryFn: () => apiRequest<Report>(base+"suggested-talent/"),
    refetchInterval: q => q.state.data && (["processing","retrying"].includes(q.state.data.status)
      || q.state.data.invitations.some(i => ["queued","sending"].includes(i.state))) ? 5000 : 30000,
  });
  const start = useMutation({
    mutationFn: () => apiRequest(base+"suggested-talent/start/", {method:"POST"}),
    onError: () => setNotice("شروع محاسبه تأیید نشد. وضعیت آگهی را بررسی کنید."),
    onSettled: () => { void report.refetch(); },
  });
  const send = useMutation({
    mutationFn: (p: Person) => apiRequest(base+"invite-candidate/", { method:"POST", body:JSON.stringify({
      revision:report.data?.revision, candidate_id:p.candidate_id, sourced_id:p.sourced_id,
    })}),
    onSuccess: () => setNotice("دعوت در صف ارسال قرار گرفت."),
    onError: () => setNotice("ثبت دعوت تأیید نشد. وضعیت تازهٔ پیشنهاد و مجوز تماس را بررسی کنید."),
    onSettled: () => { setSelected(undefined); void report.refetch(); },
  });
  if (!jobId) return <p>ابتدا یک آگهی فعال انتخاب کنید.</p>;
  const data = report.data;
  return <section dir="rtl" className="space-y-5 text-ink">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="text-xl font-bold">استعدادهای پیشنهادی</h2>
      <p className="mt-1 text-sm text-muted">امتیاز تطبیق فقط راهنمای بررسی است. تصمیم نهایی با شماست.</p></div>
      <button className="rounded-lg border border-rule px-4 py-2" disabled={report.isFetching}
        onClick={() => void report.refetch()}>به‌روزرسانی</button>
    </div>
    <p role="status">{notice}</p>
    {report.isError ? <p role="alert">دریافت پیشنهادها ممکن نشد. دوباره تلاش کنید.</p>
    : !data ? <p role="status">در حال دریافت پیشنهادها…</p> : <>
      {data.status==="not_started" && <button className={primary} disabled={start.isPending}
        onClick={()=>start.mutate()}>شروع تطبیق</button>}
      {data.status !== "ready" ? <p className={panel} role="status">{labels[data.status]}</p> :
        !data.items.length && <p className={panel}>در حال حاضر کارجوی واجد شرایطی پیدا نشد.</p>}
      <div className="grid gap-4 lg:grid-cols-2">
        {data.items.map(p => <article key={p.candidate_id || p.sourced_id} className={panel+" min-w-0 space-y-4 break-words"}>
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0"><small className="text-muted">رتبهٔ {p.rank.toLocaleString("fa-IR")} · {p.sourced_id ? "جذب مستقیم" : "استخر استعداد"}</small>
            <h3 className="mt-1 text-lg font-bold"><bdi>{p.name}</bdi></h3></div>
            <div className="shrink-0 rounded-xl bg-teal-100 px-3 py-2 font-bold text-teal-900 dark:bg-teal-950 dark:text-teal-100">
              {p.score.toLocaleString("fa-IR")} از ۱۰۰</div>
          </div>
          <div className="flex flex-wrap gap-2">{p.evidence.matched_skills.map(skill =>
            <bdi key={skill} className="rounded-full bg-wash px-3 py-1 text-sm">{skill}</bdi>)}</div>
          <details className="text-sm leading-7"><summary className="cursor-pointer font-semibold">دلایل تطبیق و شواهد</summary>
            <ul className="list-inside list-disc">{p.evidence.reasons.map(r => <li key={r}>{r}</li>)}</ul>
            {!!p.evidence.semantic_bonus && <p>امتیاز مهارت‌های نزدیک: {p.evidence.semantic_bonus.toLocaleString("fa-IR")}</p>}
            {!!p.evidence.missing_skills?.length && <p>بدون شاهد مستقیم: {p.evidence.missing_skills.join("، ")}</p>}
          </details>
          {p.invitation && <p className="text-sm">{labels[p.invitation.state]}</p>}
          {p.can_invite ? selected === p ? <div className="space-y-2 rounded-xl bg-wash p-3">
            <p>دعوت شخصی با اعتبار ۷۲ ساعت ارسال شود؟</p>
            <button disabled={send.isPending} className={primary} onClick={() => send.mutate(p)}>تأیید ارسال دعوت</button>
            <button disabled={send.isPending} className="mx-3" onClick={() => setSelected(undefined)}>انصراف</button>
          </div> : <button disabled={send.isPending} className={primary} onClick={() => {setSelected(p);setNotice("");}}>دعوت به همکاری</button>
          : !p.invitation && <p className="text-sm text-muted">مجوز یا نشانی معتبر برای دعوت موجود نیست.</p>}
        </article>)}
      </div>
      {!!data.invitations.length && <section className={panel}><h3 className="mb-3 font-bold">آخرین دعوت‌های این آگهی</h3>
        {data.invitations.map(i => <div key={i.id} className="flex flex-wrap justify-between gap-2 border-t border-rule py-3 text-sm">
          <span>{labels[i.state]}</span><time dateTime={i.created_at}>{new Date(i.created_at).toLocaleString("fa-IR")}</time>
        </div>)}</section>}
    </>}
  </section>;
}
