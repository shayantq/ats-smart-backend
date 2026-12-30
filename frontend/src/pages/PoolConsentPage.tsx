import { useState } from "react";

type Details = {
  organization: string;
  purpose: string | null;
  version: string | null;
  duration: number | null;
  expires_at: string;
  renewal: boolean;
  can_confirm: boolean;
  matching?: boolean;
  campaigns?: boolean;
  tracking?: boolean;
  suppressed?: boolean;
};

export default function PoolConsentPage({ token, base }: { token: string; base: string }) {
  const [details, setDetails] = useState<Details>();
  const [busy, setBusy] = useState(false);
  const [matching, setMatching] = useState(false);
  const [campaigns,setCampaigns] = useState(false);
  const [tracking,setTracking] = useState(false);
  const [invites, setInvites] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const valid = /^[A-Za-z0-9_-]{43}$/.test(token);

  async function submit(action: "review" | "confirm" | "confirm-matching" | "stop-matching" | "stop-campaigns" | "stop-tracking" | "withdraw") {
    if (busy || !valid || done) return;
    setBusy(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if(action==="confirm-matching" && invites) params.set("invitations","true");
      if(action.startsWith("confirm") && campaigns) params.set("campaigns","true");
      if(action.startsWith("confirm") && campaigns && tracking) params.set("tracking","true");
      const option = params.size ? "?"+params : "";
      const response = await fetch(base.replace(/\/$/, "") + "/pool-consent/" + action + "/" + option, {
        method: "POST",
        headers: { "Content-Type": "text/plain" },
        credentials: "omit",
        cache: "no-store",
        referrerPolicy: "no-referrer",
        redirect: "error",
        body: token,
      });
      if (!response.ok) {
        setError(response.status === 429 ? "تعداد درخواست‌ها زیاد است. کمی بعد دوباره تلاش کنید."
          : "پیوند نامعتبر است یا اعتبار آن پایان یافته است.");
      } else if (action === "review") {
        setDetails(await response.json());
      } else {
        setDone(action === "stop-tracking" ? "ثبت تعامل متوقف شد. دریافت پیام‌ها تغییری نکرد." :
          action === "stop-campaigns" ? "دریافت پیام‌های کمپین این سازمان متوقف شد." :
          action === "withdraw" ? "خروج شما از این استخر ثبت شد." :
          action === "stop-matching" ? "تطبیق شغلی لغو شد. رضایت نگهداری اطلاعات تغییری نکرد." : "رضایت شما ثبت شد.");
      }
    } catch {
      setError("پاسخی دریافت نشد. اتصال خود را بررسی کنید.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main lang="fa" dir="rtl" className="min-h-screen bg-paper px-4 py-12 text-ink">
      <section aria-busy={busy} className="mx-auto max-w-lg space-y-5 break-words rounded-2xl bg-[var(--surface)] p-6 leading-8 shadow">
        <h1 className="text-xl font-bold">رضایت نگهداری اطلاعات در استخر استعداد</h1>
        <p role="status">{done || (busy ? "در حال بررسی…" : "")}</p>
        {!valid && <p role="alert">پیوند کامل نیست. آن را دوباره از ایمیل باز کنید.</p>}
        {error && <p role="alert" className="text-red-800">{error}</p>}
        {valid && !done && (!details ? (
          <button type="button" disabled={busy} onClick={() => submit("review")}
            className="rounded-lg bg-blue-800 px-5 py-3 text-white">بررسی شرایط بدون ثبت رضایت</button>
        ) : (
          <>
            <h2 className="font-bold">{details.organization}</h2>
            <p>{details.purpose}</p>
            <p>{details.renewal ? "پایان رضایت فعلی" : "پایان مهلت دعوت"}{" "}
              <time dateTime={details.expires_at}>{new Date(details.expires_at).toLocaleString("fa-IR")}</time>
            </p>
            {details.can_confirm && (
              <>
                <p>با تأیید، اجازه می‌دهم اطلاعاتم برای هدف بالا به مدت {details.duration?.toLocaleString("fa-IR")} روز از زمان تأیید نگهداری شود. نسخهٔ شرایط <bdi>{details.version}</bdi></p>
                <label className="block rounded-lg border p-3">
                  <input type="checkbox" className="ml-2" checked={matching} disabled={busy}
                    onChange={e => { setMatching(e.target.checked); setInvites(false); }} />
                  اختیاری — اجازه می‌دهم در همین دوره مهارت‌ها و سابقه‌ام به‌صورت خودکار با فرصت‌های این سازمان
                  مقایسه شود و امتیاز و دلایل تطبیق در اختیار مسئول استخدام قرار گیرد.
                  این اجازه شامل ارسال پیام تبلیغاتی نیست و با پیوند خروج در ایمیل قابل لغو است.
                </label>
                {!details.suppressed && <label className="block rounded-lg border p-3">
                  <input type="checkbox" className="ml-2" checked={campaigns} disabled={busy}
                    onChange={e=>{setCampaigns(e.target.checked);setTracking(false);}}/>
                  اختیاری — اجازه می‌دهم این سازمان در دورهٔ نگهداری، بر اساس مهارت و سابقه‌ام خبرنامه و پیام‌های
                  معرفی فرصت‌های شغلی بفرستد. از طریق پیوند مدیریت رضایت می‌توانم آن را متوقف کنم.
                </label>}
                {campaigns && !details.suppressed && <label className="block rounded-lg border p-3">
                  <input type="checkbox" className="ml-2" checked={tracking} disabled={busy}
                    onChange={e=>setTracking(e.target.checked)}/>
                  اختیاری — اجازه می‌دهم زمان بارگذاری تصویر و کلیک روی پیوند کمپین برای سنجش تعامل ثبت شود.
                </label>}
                {matching && <label className="block rounded-lg border p-3">
                  <input type="checkbox" className="ml-2" checked={invites} disabled={busy}
                    onChange={e => setInvites(e.target.checked)} />
                  اجازه می‌دهم این سازمان در همین دوره برای فرصت‌های مرتبط، دعوت شغلی ایمیلی بفرستد.
                </label>}
                <button type="button" className="w-full rounded-lg bg-blue-800 px-4 py-3 text-white"
                  disabled={busy} onClick={() => submit(matching ? "confirm-matching" : "confirm")}>
                  {details.renewal ? "رضایتم را تمدید می‌کنم" : "رضایت می‌دهم"}
                </button>
              </>
            )}
            {details.tracking && <button type="button" disabled={busy} onClick={()=>submit("stop-tracking")}
              className="w-full rounded-lg border px-4 py-3">توقف ثبت تعامل بدون لغو پیام‌ها</button>}
            {details.campaigns && <button type="button" disabled={busy} onClick={()=>submit("stop-campaigns")}
              className="w-full rounded-lg border px-4 py-3">توقف پیام‌های کمپین این سازمان</button>}
            {details.matching && <button type="button" disabled={busy} onClick={() => submit("stop-matching")}
              className="w-full rounded-lg border px-4 py-3">فقط تطبیق شغلی را لغو می‌کنم</button>}
            <p>خروج از این استخر به درخواست‌های استخدام شما آسیبی نمی‌زند.</p>
            <button type="button" disabled={busy} onClick={() => submit("withdraw")}
              className="w-full rounded-lg border border-red-800 px-4 py-3 text-red-800">لغو رضایت و خروج از این استخر</button>
          </>
        ))}
      </section>
    </main>
  );
}
