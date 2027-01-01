import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiRequest } from "../services/apiClient";
import {checkedHint,forgetReferral} from "../services/referralHint";

type Offer = { job_id:string;organization: string; title: string; description: string; skills: string[]; expires_at: string };
const outcomes = {
  accept:"درخواست استخدام شما ثبت شد. می‌توانید آن را در پورتال کارجو پیگیری کنید.",
  reject:"دعوت را رد کردید. درخواست استخدامی ثبت نشد.",
  block:"دریافت دعوت شغلی از این سازمان متوقف شد.",
};
type Decision = keyof typeof outcomes;

export default function JobInvitation({ token, account }: { token: string; account: string }) {
  const [decision,setDecision] = useState<Decision>();
  const [done,setDone] = useState("");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const post = <T,>(action: string,code?:string) => apiRequest<T>("/job-invitations/"+action+"/", {
    method:"POST", headers:{"Content-Type":"text/plain",...(code?{"X-Referral-Code":code}:{})}, body:token, cache:"no-store", referrerPolicy:"no-referrer",
  });
  const result = useQuery({queryKey:["invitation-review",account],queryFn:()=>post<Offer>("review"),
    retry:false, gcTime:0, refetchOnWindowFocus:false, enabled:!done});
  const offer = result.data;
  async function submit(action: Decision) {
    setBusy(true);
    setError("");
    try {
      const hint=action==="accept"&&offer?.job_id?await checkedHint(offer.job_id).catch(()=>undefined):undefined;
      const result=await post<{referral_message?:string}>(action,hint?.code);
      if(action==="accept"&&offer?.job_id)forgetReferral(offer.job_id);
      setDone(outcomes[action]+(result?.referral_message?" "+result.referral_message:""));
    } catch {
      setError("نتیجه تأیید نشد. ممکن است دعوت منقضی یا قبلاً استفاده شده باشد. پورتال خود را بررسی کنید.");
    } finally {setBusy(false);}
  }
  return <section dir="rtl" className="mx-auto my-10 max-w-2xl space-y-5 rounded-2xl border border-rule bg-surface p-6 leading-8 text-ink shadow-sm">
    <h1 className="text-xl font-bold">دعوت به همکاری</h1>
    {done ? <p role="status">{done}</p> : result.isError ?
      <p role="alert">دعوت در دسترس نیست. با همان ایمیل دریافت‌کننده وارد شوید و اعتبار پیوند را بررسی کنید.</p>
    : !offer ? <p role="status">در حال بررسی دعوت…</p> : <>
      <p className="text-muted">{offer.organization}</p>
      <h2 className="break-words text-2xl font-bold">{offer.title}</h2>
      <p className="whitespace-pre-line break-words">{offer.description}</p>
      <div className="flex flex-wrap gap-2">{offer.skills.map(s =>
        <bdi key={s} className="rounded-full bg-wash px-3 text-sm">{s}</bdi>)}</div>
      <p>مهلت پاسخ تا {new Date(offer.expires_at).toLocaleString("fa-IR")}</p>
      <p>فقط با تأیید پذیرش، درخواست استخدام برای این موقعیت ثبت می‌شود.</p>
      {decision ? <div className="space-y-3 rounded-xl bg-wash p-4">
        <p>{decision==="accept" ? "برای این موقعیت درخواست استخدام ثبت شود؟" :
          decision==="reject" ? "این دعوت را رد می‌کنید؟" : "این دعوت بسته شود و دعوت‌های بعدی این سازمان متوقف شوند؟"}</p>
        <button disabled={busy} className="rounded-lg bg-blue-700 px-5 py-2 text-white" onClick={()=>submit(decision)}>
          {decision==="accept" ? "تأیید و ثبت درخواست" : decision==="reject" ? "تأیید رد دعوت" : "تأیید توقف دعوت‌ها"}</button>
        <button disabled={busy} className="mx-3" onClick={()=>setDecision(undefined)}>بازگشت</button>
      </div> : <div className="flex flex-wrap gap-3">
        <button className="rounded-lg bg-blue-700 px-5 py-2 text-white" onClick={()=>setDecision("accept")}>پذیرش دعوت</button>
        <button className="rounded-lg border border-rule px-5 py-2" onClick={()=>setDecision("reject")}>رد دعوت</button>
        <button className="text-sm underline" onClick={()=>setDecision("block")}>توقف دعوت‌های این سازمان</button>
      </div>}
      {error && <p role="alert">{error}</p>}
    </>}
    <a className="inline-block text-sm underline" href="/">بازگشت به پورتال</a>
  </section>;
}
