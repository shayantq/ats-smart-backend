import { useState } from "react";

type Details = {
  organization: string;
  purpose: string | null;
  version: string | null;
  duration: number | null;
  expires_at: string;
  renewal: boolean;
  can_confirm: boolean;
};

export default function PoolConsentPage({ token, base }: { token: string; base: string }) {
  const [details, setDetails] = useState<Details>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const valid = /^[A-Za-z0-9_-]{43}$/.test(token);

  async function submit(action: "review" | "confirm" | "withdraw") {
    if (busy || !valid || done) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(base.replace(/\/$/, "") + "/pool-consent/" + action + "/", {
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
        setDone(action === "withdraw" ? "خروج شما از این استخر ثبت شد." : "رضایت شما ثبت شد.");
      }
    } catch {
      setError("پاسخی دریافت نشد. اتصال خود را بررسی کنید.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main lang="fa" dir="rtl" className="min-h-screen bg-slate-100 px-4 py-12 text-slate-900">
      <section aria-busy={busy} className="mx-auto max-w-lg space-y-5 break-words rounded-2xl bg-white p-6 leading-8 shadow">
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
                <button type="button" className="w-full rounded-lg bg-blue-800 px-4 py-3 text-white"
                  disabled={busy} onClick={() => submit("confirm")}>
                  {details.renewal ? "رضایتم را تمدید می‌کنم" : "رضایت می‌دهم"}
                </button>
              </>
            )}
            <p>خروج از این استخر به درخواست‌های استخدام شما آسیبی نمی‌زند.</p>
            <button type="button" disabled={busy} onClick={() => submit("withdraw")}
              className="w-full rounded-lg border border-red-800 px-4 py-3 text-red-800">لغو رضایت و خروج از این استخر</button>
          </>
        ))}
      </section>
    </main>
  );
}
