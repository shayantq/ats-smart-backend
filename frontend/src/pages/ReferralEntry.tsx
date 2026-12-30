import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, apiRequest } from "../services/apiClient";
import { rememberReferral } from "../services/referralHint";

type Preview = {
  job_id?: string;
  company: string;
  title?: string;
  email?: string;
  existing?: boolean;
  resume?: boolean;
  kind?: string;
};
const post = <T,>(path: string, data: unknown) =>
  apiRequest<T>("/referrals/" + path + "/", {
    method: "POST",
    auth: false,
    body: JSON.stringify(data),
  });
const errorText = (e: unknown) =>
  e instanceof ApiError ? e.message : "ارتباط برقرار نشد. دوباره تلاش کنید.";

export default function ReferralEntry({
  value,
  invite,
}: {
  value: string;
  invite: boolean;
}) {
  const started = useRef(false);
  const [detail, setDetail] = useState<Preview>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    post<Preview>(
      invite ? "review" : "visit",
      invite ? { token: value } : { code: value },
    )
      .then((data) => {
        if (!invite && data.job_id) rememberReferral(data.job_id, value);
        setDetail(data);
      })
      .catch((e) => setError(
        e instanceof ApiError && [400, 404, 410, 422].includes(e.status)
          ? "این پیوند معرفی معتبر نیست یا اعتبار آن تمام شده است. از فرستنده پیوند تازه بخواهید."
          : errorText(e),
      ));
  }, [invite, value]);
  async function respond(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    const data = event && new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      if (invite) {
        await post("answer", {
          token: value,
          accept: !!data,
          consent: !!data?.has("consent"),
          password: data?.get("password"),
          create_account: !!data?.has("create"),
        });
        setNotice(
          data
            ? "دعوت تأیید شد. برای ادامه با حساب خود وارد شوید."
            : "دعوت رد شد و اطلاعات ارسالی پاک شد.",
        );
      } else {
        await post("signup", { code: value, email: data?.get("email") });
        setNotice(
          "درخواست تأیید ثبت شد. پیوند ایمیل تا ۷۲ ساعت پس از صدور معتبر است.",
        );
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const blocked = detail?.existing && !detail.title;
  return (
    <main dir="rtl" className="mx-auto max-w-xl px-5 py-12">
      <article className="source-box bg-[var(--surface)] shadow-sm">
        <p className="text-sm font-bold text-teal-800 dark:text-teal-300">
          سامانه جذب • معرفی کارکنان
        </p>
        {notice ? (
          <p role="status">{notice}</p>
        ) : detail ? (
          <>
            <h1 className="text-2xl font-bold">
              {detail.title ||
                (detail.kind === "Finance"
                  ? "عضویت در امور مالی"
                  : "عضویت به‌عنوان کارمند")}
            </h1>
            <p>
              {detail.company} {detail.email && <bdi>{detail.email}</bdi>}
            </p>
            {detail.title && (
              <p className="text-sm text-muted">
                تأیید این معرفی به‌تنهایی درخواست استخدام ثبت نمی‌کند.
              </p>
            )}
            {blocked ? (
              <p role="alert">
                این ایمیل حساب دارد. برای دریافت مجوز با مدیر سازمان تماس
                بگیرید.
              </p>
            ) : (
              <form onSubmit={respond} className="space-y-4">
                {!invite ? (
                  <label className="block">
                    ایمیل برای دریافت پیوند تأیید
                    <input
                      name="email"
                      type="email"
                      dir="ltr"
                      className="candidate-field"
                      required
                    />
                  </label>
                ) : (
                  <>
                    <label className="block">
                      {detail.existing
                        ? "رمز عبور حساب موجود"
                        : "رمز عبور جدید (حداقل ۸ کاراکتر)"}
                      <input
                        name="password"
                        dir="ltr"
                        className="candidate-field"
                        autoComplete={
                          detail.existing ? "current-password" : "new-password"
                        }
                        type="password"
                        minLength={8}
                        maxLength={128}
                        required
                      />
                    </label>
                    {!detail.existing && (
                      <label className="block">
                        <input type="checkbox" name="create" required /> با این
                        ایمیل برای من حساب ساخته شود.
                      </label>
                    )}
                    <label className="block">
                      <input type="checkbox" name="consent" required /> با ثبت و
                      پردازش اطلاعات حسابم برای{" "}
                      {detail.title
                        ? "بررسی این معرفی در سازمان بالا"
                        : "عضویت در سازمان بالا"}{" "}
                      موافقم.{" "}
                      {detail.kind === "direct"
                        ? "منابع انسانی این سازمان تا ۳۰ روز ایمیل من را می‌بیند. "
                        : ""}
                      {detail.resume
                        ? "منابع انسانی تا ۳۰ روز به رزومهٔ ارسالی دسترسی دارد."
                        : ""}
                    </label>
                  </>
                )}
                <button className="source-action" disabled={busy}>
                  {invite ? "تأیید دعوت" : "دریافت پیوند تأیید"}
                </button>
              </form>
            )}
            {invite && (
              <button
                className="source-link"
                disabled={busy}
                onClick={() => respond()}
              >
                رد دعوت
              </button>
            )}
          </>
        ) : (
          !error && <p role="status">بررسی پیوند…</p>
        )}
        {error && (
          <p role="alert" className="text-red-700 dark:text-red-300">
            {error}
          </p>
        )}
        <button
          className="source-link"
          onClick={() => {
            history.replaceState(null, "", "/");
            location.reload();
          }}
        >
          بازگشت به سامانه
        </button>
      </article>
    </main>
  );
}
