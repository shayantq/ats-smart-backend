import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  BriefcaseBusiness,
  Check,
  Copy,
  FileUp,
  Link2,
  Mail,
  Search,
  Send,
  Share2,
  UserPlus,
  X,
} from "lucide-react";
import { Button, Dialog, EmptyState } from "../components/WorkspaceUI";
import { apiRequest, ApiError } from "../services/apiClient";
import "./opportunities.css";

type Job = {
  id: string;
  title: string;
  department?: string | null;
  required_seniority: string | null;
  amount: string | null;
  currency: string | null;
  probation_days: number | null;
};
type Link = {
  created_at: string;
  id: string;
  job_id: string;
  title: string;
  code: string;
  active: boolean;
  status: "active" | "expired" | "revoked" | "closed";
  clicks: number;
  registrations: number;
  applications: number;
};
type Props = {
  jobs: Job[];
  links: Link[];
  mode: "jobs" | "direct" | "links";
  refresh: () => Promise<unknown>;
  closeDirect: () => void;
};
const digits = (v: string | number) =>
  String(v).replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[+d]);
const normalize = (v: string) =>
  v
    .trim()
    .toLowerCase()
    .replace(/ي/g, "ی")
    .replace(/ك/g, "ک")
    .replace(/[\s‌]/g, "");
const levels: Record<string, string> = {
  senior: "ارشد",
  junior: "تازه‌کار",
  mid: "میانی",
  lead: "راهبر",
  intern: "کارآموز",
};
const level = (v: string) => levels[v.toLowerCase()] ?? v;
const url = (job: string, code: string) =>
  location.origin + "/jobs/" + encodeURIComponent(job) + "?ref=" + encodeURIComponent(code);
const failure = (e: unknown) =>
  e instanceof ApiError && e.status === 403
    ? "مجوز معرفی ندارید. دسترسی را با مدیر سازمان بررسی کنید."
    : e instanceof ApiError
      ? e.message
      : "ارتباط قطع شد. وضعیت را بررسی و دوباره تلاش کنید.";
function amount(value: string) {
  const [whole, decimals] = value.split(".");
  const fraction = decimals?.replace(/0+$/, "");
  return digits(
    whole.replace(/\B(?=(\d{3})+(?!\d))/g, "٬") +
      (fraction ? "٫" + fraction : ""),
  );
}

function Direct({
  jobs,
  initial,
  close,
  refresh,
  done,
}: {
  jobs: Job[];
  initial: string;
  close: () => void;
  refresh: Props["refresh"];
  done: () => void;
}) {
  const [id, select] = useState(initial);
  const [file, pick] = useState<File>();
  const [invalid, warn] = useState("");
  const [error, fail] = useState("");
  const [progress, report] = useState<number>();
  const pending = useRef<AbortController | null>(null);
  const dirty = useRef(false);
  const busy = progress !== undefined;
  useEffect(() => () => pending.current?.abort(), []);
  function choose(files: FileList) {
    if (busy || !files.length) return;
    dirty.current = true;
    const f = files[0];
    const problem =
      files.length !== 1
        ? "فقط یک رزومه انتخاب کنید."
        : !f.size ||
            !f.name.toLowerCase().endsWith(".pdf") ||
            f.type !== "application/pdf"
          ? "یک فایل PDF معتبر انتخاب کنید."
          : f.size > 3145728
            ? "حجم فایل باید حداکثر ۳ مگابایت باشد."
            : "";
    warn(problem);
    pick(problem ? undefined : f);
    fail("");
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending.current || invalid || !jobs.some((j) => j.id === id)) return;
    const body = new FormData(e.currentTarget);
    body.delete("resume");
    if (file) body.set("resume", file, "resume.pdf");
    const controller = new AbortController();
    pending.current = controller;
    report(0);
    fail("");
    try {
      await apiRequest("/referrals/submit/", {
        method: "POST",
        body,
        signal: controller.signal,
        uploadProgress: report,
      });
      done();
    } catch (e) {
      fail(
        controller.signal.aborted
          ? "ارسال در مرورگر متوقف شد. قبل از تلاش دوباره، پیگیری معرفی را بررسی کنید."
          : failure(e),
      );
    } finally {
      pending.current = null;
      report(undefined);
      void refresh();
    }
  }
  return (
    <Dialog
      title="معرفی مستقیم"
      busy={busy}
      className="opp-dialog"
      onClose={() => {
        if (!dirty.current || window.confirm("فرم معرفی بدون ذخیره بسته شود؟"))
          close();
      }}
    >
      <form
        className="opp-form"
        onChange={() => (dirty.current = true)}
        onSubmit={submit}
      >
        {id && !jobs.some((j) => j.id === id) && (
          <p role="alert">این فرصت دیگر فعال نیست. فرصت دیگری انتخاب کنید.</p>
        )}
        <fieldset disabled={busy}>
          <label>
            فرصت شغلی
            <select
              data-start={!initial || undefined}
              required
              name="job_id"
              value={id}
              onChange={(e) => select(e.target.value)}
            >
              <option value="">انتخاب فرصت شغلی</option>
              {jobs.map((j) => (
                <option key={j.id} value={j.id}>
                  {j.title}
                </option>
              ))}
            </select>
          </label>
          <div className="opp-pair">
            <label>
              نام کارجو (اختیاری)
              <input
                name="candidate_name"
                data-start={!!initial || undefined}
                autoComplete="off"
                maxLength={120}
              />
            </label>
            <label>
              ایمیل کارجو
              <input
                name="email"
                required
                type="email"
                dir="ltr"
                autoComplete="off"
                maxLength={254}
              />
            </label>
          </div>
          <label>
            یادداشت برای منابع انسانی (اختیاری)
            <textarea
              name="note"
              maxLength={1000}
              rows={3}
              placeholder="از تجربهٔ همکاری و مهارت‌های مرتبط بنویسید."
            />
          </label>
          <div>
            <label
              className="opp-drop"
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                choose(e.dataTransfer.files);
              }}
            >
              <FileUp aria-hidden size={22} />
              <span>
                {file ? (
                  <bdi>{file.name}</bdi>
                ) : (
                  "رزومه را اینجا رها یا انتخاب کنید"
                )}
              </span>
              <small>اختیاری · PDF تا ۳ مگابایت</small>
              <input
                aria-label="انتخاب رزومه"
                type="file"
                name="resume"
                accept=".pdf,application/pdf"
                onChange={(e) => {
                  if (e.target.files) choose(e.target.files);
                  e.target.value = "";
                }}
              />
            </label>
            {invalid && <p role="alert">{invalid}</p>}
            {(file || invalid) && (
              <Button
                onClick={() => {
                  pick(undefined);
                  warn("");
                }}
              >
                <X size={16} />
                حذف فایل
              </Button>
            )}
          </div>
          <label className="opp-check">
            <input type="checkbox" name="permission" required value="true" />
            برای ارسال این اطلاعات از کارجو اجازه گرفته‌ام.
          </label>
        </fieldset>
        {error && <p role="alert">{error}</p>}
        {busy && (
          <div role="status">
            <progress aria-label="ارسال اطلاعات" max={100} value={progress} />
            {progress === 100
              ? "در انتظار پاسخ سرور…"
              : digits(progress!) + "٪ ارسال شد"}
          </div>
        )}
        <footer>
          <Button
            primary
            type="submit"
            disabled={
              busy || !!invalid || (!!id && !jobs.some((j) => j.id === id))
            }
          >
            ارسال معرفی
          </Button>
          {busy ? (
            <Button onClick={() => pending.current?.abort()}>توقف ارسال</Button>
          ) : (
            <span>ثبت نهایی به تأیید کارجو نیاز دارد.</span>
          )}
        </footer>
      </form>
    </Dialog>
  );
}

export default function Opportunities({
  jobs,
  links,
  mode,
  refresh,
  closeDirect,
}: Props) {
  const [direct, open] = useState<string | undefined>(
    mode === "direct" ? "" : undefined,
  );
  const [term, search] = useState("");
  const [seniority, filter] = useState("");
  const [reward, limit] = useState(false);
  const [shared, share] = useState("");
  const [revoking, revoke] = useState<Link>();
  const [pending, lock] = useState("");
  const [message, tell] = useState("");
  const [error, fail] = useState("");
  const [copied, mark] = useState("");
  const list = mode === "links";
  const active = new Map(
    links.filter((l) => l.active).map((l) => [l.job_id, l]),
  );
  const results = jobs.filter(
    (j) =>
      (!reward || j.amount != null) &&
      (!seniority || seniority === j.required_seniority) &&
      normalize([j.title, j.department].join(" ")).includes(normalize(term)),
  );
  const records = links.filter((l) =>
    normalize(l.title).includes(normalize(term)),
  );
  const count = list ? records.length : results.length;
  async function copy(job: string, code: string) {
    mark("");
    try {
      await navigator.clipboard.writeText(url(job,code));
      mark(code);
      tell("لینک معرفی کپی شد.");
    } catch {
      share(code);
      tell("دسترسی کپی بسته است. نشانی معرفی را انتخاب و کپی کنید.");
    }
  }
  async function perform(id: string, work: () => Promise<void>) {
    if (pending) return;
    lock(id);
    tell("");
    fail("");
    try {
      await work();
    } catch (e) {
      fail(failure(e));
    } finally {
      await refresh();
      lock("");
    }
  }
  function actions(job: string, title: string, l?: Link) {
    const address = l ? url(job,l.code) : "";
    const encoded = encodeURIComponent(address);
    const subject = encodeURIComponent("فرصت همکاری در موقعیت " + title);
    return (
      <>
        <footer>
          <Button
            primary
            disabled={!!pending}
            onClick={() =>
              perform(job, async () => {
                const result = await apiRequest<{ code: string }>(
                  "/referrals/links/",
                  { method: "POST", body: JSON.stringify({ job_id: job }) },
                );
                if (!l || l.code !== result.code) share(result.code);
                await copy(job,result.code);
              })
            }
          >
            {pending === job ? (
              "در حال بررسی…"
            ) : l ? (
              <>{copied === l.code ? <Check /> : <Copy />}کپی لینک</>
            ) : (
              <>
                <Link2 />
                ساخت لینک
              </>
            )}
          </Button>
          {!list && (
            <Button
              onClick={() => {
                tell("");
                open(job);
              }}
            >
              <UserPlus />
              معرفی مستقیم
            </Button>
          )}
          {l && (
            <Button
              aria-label={"اشتراک لینک " + title}
              title="اشتراک لینک"
              aria-haspopup="dialog"
              onClick={() => share(shared === l.code ? "" : l.code)}
            >
              <Share2 />
            </Button>
          )}
          {l && list && (
            <Button
              onClick={() => {
                fail("");
                revoke(l);
              }}
            >
              لغو لینک
            </Button>
          )}
        </footer>
        {l && shared === l.code && (
          <Dialog title={"اشتراک لینک · "+title} className="opp-dialog opp-link-dialog" onClose={()=>share("")}>
          <div className="opp-share">
            <p role="status">{copied===l.code?"نشانی کپی شد.":"برای کپی دستی، نشانی را انتخاب کنید."}</p>
            <input
              data-start aria-label="نشانی معرفی"
              dir="ltr"
              readOnly
              value={address}
              onFocus={(e) => e.target.select()}
            />
            <div>
              <a
                target="_blank"
                rel="noopener noreferrer"
                href={
                  "https://www.linkedin.com/sharing/share-offsite/?url=" +
                  encoded
                }
              >
                لینکدین
              </a>
              <a
                target="_blank"
                rel="noopener noreferrer"
                href={
                  "https://t.me/share/url?url=" + encoded + "&text=" + subject
                }
              >
                <Send />
                تلگرام
              </a>
              <a
                href={
                  "mailto:?subject=" +
                  subject +
                  "&body=" +
                  subject +
                  "%0D%0A" +
                  encoded
                }
              >
                <Mail />
                ایمیل
              </a>
            </div>
          </div></Dialog>
        )}
      </>
    );
  }
  function close() {
    open(undefined);
    if (mode === "direct") closeDirect();
  }
  return (
    <div className="opp">
      <div className="opp-tools">
        <label>
          <Search size={18} />
          <input
            aria-label="جست‌وجو"
            type="search"
            value={term}
            onChange={(e) => search(e.target.value)}
            placeholder={list ? "جست‌وجوی عنوان شغل" : "جست‌وجوی شغل یا واحد"}
          />
        </label>
        {!list && (
          <>
            <select
              aria-label="سطح تجربه"
              value={seniority}
              onChange={(e) => filter(e.target.value)}
            >
              <option value="">همهٔ سطح‌ها</option>
              {[...new Set(jobs.map((j) => j.required_seniority))].map(
                (s) =>
                  s && (
                    <option key={s} value={s}>
                      {level(s)}
                    </option>
                  ),
              )}
            </select>
            <button
              type="button"
              aria-pressed={reward}
              onClick={() => limit(!reward)}
            >
              {reward && <Check size={16} />}فقط پاداش‌دار
            </button>
          </>
        )}
        <span aria-live="polite">
          {digits(count)} {list ? "لینک" : "فرصت فعال"}
        </span>
      </div>
      {message && <p role="status">{message}</p>}
      {mode === "direct" && direct === undefined && jobs.length > 0 && (
        <Button
          onClick={() => {
            tell("");
            open("");
          }}
        >
          معرفی کارجوی دیگر
        </Button>
      )}
      {error && !revoking && <p role="alert">{error}</p>}
      {!count && (
        <EmptyState
          icon={BriefcaseBusiness}
          title={
            term || reward || seniority
              ? "نتیجه‌ای پیدا نشد"
              : list
                ? "هنوز لینکی نساخته‌اید"
                : "فرصت فعالی وجود ندارد"
          }
        >
          {term || reward || seniority ? (
            <Button
              onClick={() => {
                search("");
                filter("");
                limit(false);
              }}
            >
              پاک کردن فیلترها
            </Button>
          ) : list ? (
            "از بخش فرصت‌های شغلی لینک بسازید."
          ) : (
            "بعداً دوباره بررسی کنید."
          )}
        </EmptyState>
      )}
      <div className="opp-grid">
        {list
          ? records.map((l) => (
              <article key={l.id}>
                <header>
                  <div>
                    <h2>{l.title}</h2>
                    <p>
                      ساخته‌شده در{" "}
                      {new Date(l.created_at).toLocaleDateString("fa-IR")}
                    </p>
                  </div>
                  <span>
                    {
                      {
                        active: "فعال",
                        closed: "شغل بسته",
                        expired: "منقضی",
                        revoked: "لغوشده",
                      }[l.status]
                    }
                  </span>
                </header>
                <p>
                  {digits(l.clicks)} بازدید · {digits(l.registrations)} ثبت‌نام
                  · {digits(l.applications)} درخواست
                </p>
                {l.active && actions(l.job_id, l.title, l)}
              </article>
            ))
          : results.map((j) => {
              const link = active.get(j.id);
              return (
                <article key={j.id}>
                  <header>
                    <div>
                      <h2>{j.title}</h2>
                      <p>
                        {[
                          j.department,
                          j.required_seniority && level(j.required_seniority),
                        ]
                          .filter(Boolean)
                          .join(" ‌·‌ ")}
                      </p>
                    </div>
                    {link && (
                      <span>
                        <Link2 size={15} />
                        لینک فعال
                      </span>
                    )}
                  </header>
                  <div className="opp-pay">
                    {j.amount != null ? (
                      <>
                        <div>
                          پاداش معرفی
                          <strong>
                            {amount(j.amount)}{" "}
                            <small>
                              {j.currency === "IRR" ? "ریال" : j.currency}
                            </small>
                          </strong>
                        </div>
                        <div>
                          دورهٔ آزمایشی
                          <strong>
                            {j.probation_days
                              ? digits(j.probation_days) + " روز"
                              : "بدون دوره"}
                          </strong>
                        </div>
                      </>
                    ) : (
                      <span>برای این فرصت پاداشی تعیین نشده است.</span>
                    )}
                  </div>
                  {actions(j.id, j.title, link)}
                </article>
              );
            })}
      </div>
      {direct !== undefined && jobs.length > 0 && (
        <Direct
          jobs={jobs}
          initial={direct}
          close={close}
          refresh={refresh}
          done={() => {
            open(undefined);
            tell("معرفی در انتظار تأیید کارجو است.");
          }}
        />
      )}
      {revoking && (
        <Dialog
          title="لغو لینک معرفی"
          busy={!!pending}
          onClose={() => revoke(undefined)}
          className="opp-dialog"
        >
          <div className="opp-form">
            <p>
              لینک «{revoking.title}» و دعوت‌های در انتظار آن از اعتبار
              می‌افتند. ادامه می‌دهید؟
            </p>
            {error && <p role="alert">{error}</p>}
            <footer>
              <Button
                data-start
                disabled={!!pending}
                onClick={() => revoke(undefined)}
              >
                بازگشت
              </Button>
              <Button
                disabled={!!pending}
                onClick={() =>
                  perform(revoking.job_id, async () => {
                    await apiRequest("/referrals/links/" + revoking.id + "/", {
                      method: "DELETE",
                    });
                    revoke(undefined);
                    tell("لینک لغو شد.");
                  })
                }
              >
                تأیید لغو لینک
              </Button>
            </footer>
          </div>
        </Dialog>
      )}
    </div>
  );
}
