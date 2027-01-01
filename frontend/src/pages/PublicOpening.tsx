import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  BriefcaseBusiness,
  Building2,
  Handshake,
  Mail,
  ArrowLeft,
  CheckCircle2,
} from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import ThemeControl from "../components/ThemeControl";
import { fetchActiveJobs } from "../services/jobsApi";
import {
  checkedHint,
  definitive,
  forgetReferral,
  memoryOnly,
  openEntry,
  postPublic,
  type Entry,
} from "../services/referralHint";
import "./public-opening.css";

type Props = {
  entry: Entry;
  userRole?: string;
  onContinue: (job?: string, register?: boolean) => void;
};

function OtherOpenings({ exclude }: { exclude?: string }) {
  const jobs = useQuery({
    queryKey: ["jobs", "active"],
    queryFn: fetchActiveJobs,
    retry: false,
  });
  const others = jobs.data?.filter((j) => j.job_id !== exclude);
  return (
    <section className="opening-others">
      <h2>فرصت‌های شغلی دیگر</h2>
      {jobs.isError ? (
        <button className="source-link" onClick={() => jobs.refetch()}>
          تلاش دوباره برای دریافت فرصت‌ها
        </button>
      ) : jobs.isPending ? (
        <p role="status">دریافت فرصت‌ها…</p>
      ) : others?.length ? (
        others.map((j) => (
          <a key={j.job_id} href={"/jobs/" + j.job_id}>
            {j.title}
            <ArrowLeft size={17} aria-hidden />
          </a>
        ))
      ) : (
        <p>فعلاً فرصت دیگری موجود نیست.</p>
      )}
    </section>
  );
}
export default function PublicOpening({ entry, userRole, onContinue }: Props) {
  const current = useRef(entry);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");
  const [others, setOthers] = useState(false);
  const result = useQuery({
    queryKey: [
      "public-opening",
      entry.job,
      entry.pending?.visit,
      entry.invalid,
    ],
    queryFn: async () => {
      const data = await openEntry(current.current);
      if (data.detail)
        current.current = { job: data.detail.job_id, invalid: data.invalid };
      return data;
    },
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: "always",
    refetchOnReconnect: true,
  });
  const detail = result.data?.detail;
  const code = result.data?.code;
  const { refetch } = result;
  useEffect(() => {
    if (!code || !detail?.valid_until) return;
    const timer = setTimeout(
      () => void refetch(),
      Math.max(0, Date.parse(detail.valid_until) - Date.now() + 50),
    );
    return () => clearTimeout(timer);
  }, [detail, code, refetch]);
  async function signup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!detail || !code || busy) return;
    const email = new FormData(event.currentTarget).get("email");
    setBusy(true);
    setError("");
    try {
      const hint = await checkedHint(detail.job_id, code);
      if (!hint) {
        await refetch();
        return;
      }
      await postPublic("signup", {
        code,
        email,
        job_id: detail.job_id,
        tenant_id: detail.tenant_id,
        visit_id: hint.visit,
      });
      setSent(true);
    } catch (e) {
      if (definitive(e)) await refetch();
      setError(
        "ارسال درخواست تأیید ممکن نشد. نشانی ایمیل را بررسی کنید و دوباره تلاش کنید.",
      );
    } finally {
      setBusy(false);
    }
  }
  const invalid = result.data?.invalid || definitive(result.error);
  const valid = !!code && !result.isError;
  function proceed(register = false) {
    if (detail && invalid) forgetReferral(detail.job_id);
    onContinue(detail?.job_id ?? (entry.job || undefined), register);
  }
  return (
    <main dir="rtl" className="opening">
      <header>
        <strong>
          <BriefcaseBusiness size={22} aria-hidden />
          فرصت‌های شغلی
        </strong>
        <ThemeControl />
      </header>
      {result.isPending && !result.isPaused ? (
        <p role="status">در حال بررسی فرصت شغلی…</p>
      ) : (
        <>
          {invalid ? (
            <p className="opening-warning" role="alert">
              این پیوند معرفی معتبر نیست یا اعتبار آن تمام شده است. برای
              فرصت‌های فعال می‌توانید بدون این پیوند درخواست بدهید.
            </p>
          ) : (
            (result.isError || result.isPaused) && (
              <div className="opening-warning" role="alert">
                بررسی پیوند ممکن نشد. اتصال را بررسی کنید.{" "}
                <button className="source-link" onClick={() => refetch()}>
                  تلاش دوباره
                </button>
              </div>
            )
          )}
          {detail && (
            <article>
              <div className="opening-copy">
                <p className="opening-company">
                  <Building2 aria-hidden size={18} />
                  {detail.company}
                  {detail.department && " · " + detail.department}
                </p>
                <h1>{detail.title}</h1>
                {valid && (
                  <div className="opening-welcome" role="status">
                    <Handshake aria-hidden size={24} />
                    <div>
                      <strong>
                        خوش آمدید، یکی از اعضای تیم شما را برای این موقعیت معرفی
                        کرده است.
                      </strong>
                      <p>
                        پیش از ارسال رزومه، پیوند ایمیل را تأیید کنید. اعتبار
                        معرفی هنگام ثبت درخواست بررسی می‌شود.
                      </p>
                    </div>
                  </div>
                )}
                {valid && memoryOnly() && (
                  <p role="status">
                    مرورگر امکان ذخیرهٔ معرفی را نمی‌دهد. در همین صفحه ادامه
                    دهید.
                  </p>
                )}
                {detail.description && (
                  <>
                    <h2>شرح موقعیت</h2>
                    <p className="opening-description">{detail.description}</p>
                  </>
                )}
                {!!detail.skills.length && (
                  <>
                    <h2>مهارت‌های مورد نیاز</h2>
                    <ul>
                      {detail.skills.map((s, i) => (
                        <li key={i}>
                          <bdi>{s}</bdi>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </div>
              <aside>
                {valid &&
                  (sent ? (
                    <div role="status">
                      <CheckCircle2 aria-hidden />
                      <p>
                        درخواست تأیید ثبت شد. پیوند ایمیل تا ۷۲ ساعت پس از صدور
                        معتبر است.
                      </p>
                    </div>
                  ) : (
                    <form onSubmit={signup}>
                      <h2>
                        <Mail size={19} aria-hidden />
                        تأیید معرفی
                      </h2>
                      <p>این مرحله فقط برای تأیید ایمیل است. درخواست استخدام بعد از ارسال رزومه ثبت می‌شود.</p>
                      <label>
                        ایمیل حساب کارجویی
                        <input
                          type="email"
                          name="email"
                          required
                          autoComplete="email"
                          dir="ltr"
                          spellCheck={false}
                          placeholder="name@example.com"
                        />
                      </label>
                      <button disabled={busy} className="source-action">
                        {busy ? "در حال ثبت…" : "دریافت پیوند تأیید"}
                      </button>
                      {error && <p role="alert">{error}</p>}
                    </form>
                  ))}
                <div className="opening-actions">
                  <button
                    className={valid ? "source-link" : "source-action"}
                    disabled={busy}
                    onClick={() => proceed()}
                  >
                    {userRole
                      ? userRole === "Candidate"
                        ? "ادامه و ارسال رزومه"
                        : "بازگشت به پنل"
                      : "ورود به حساب کارجویی"}
                    <ArrowLeft aria-hidden size={16} />
                  </button>
                  {!userRole && (
                    <button
                      className="source-link"
                      disabled={busy}
                      onClick={() => proceed(true)}
                    >
                      ساخت حساب کارجویی
                    </button>
                  )}
                  {valid && <p>بدون تأیید ایمیل هم می‌توانید درخواست بدهید.</p>}
                </div>
              </aside>
            </article>
          )}
          {!detail && (
            <button className="source-link" onClick={() => proceed()}>
              ادامه در سامانه
            </button>
          )}
          {detail && (
            <button
              className="source-link"
              aria-expanded={others}
              onClick={() => setOthers(!others)}
            >
              {others ? "بستن فهرست فرصت‌ها" : "مشاهدهٔ فرصت‌های دیگر"}
            </button>
          )}
          {(!detail || others) && <OtherOpenings exclude={detail?.job_id} />}
        </>
      )}
    </main>
  );
}
