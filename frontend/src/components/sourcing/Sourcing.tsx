import { EmptyState, Dialog } from "../WorkspaceUI";
import {
  History,
  Linkedin,
  FolderPlus,
  RefreshCw,
  FileInput,
} from "lucide-react";
import ImportFile from "./ImportFile";
import "./imports.css";
import { useState, useRef, useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAppSelector } from "../../store/hooks";
import { apiRequest } from "../../services/apiClient";
import {
  active,
  base,
  importJob,
  integration,
  methods,
  pools,
  states,
  submit,
} from "../../services/sourcingApi";
import type {
  Connection,
  ImportJob,
  ImportPage,
  Pool,
} from "../../services/sourcingApi";
import ConflictReview, { labels } from "./ConflictReview";

const statusNames: Record<string, string> = {
  pending: "در انتظار تأیید",
  connected: "متصل",
  expired: "منقضی شده",
  disconnected: "قطع",
  revoked: "مجوز لغو شده",
};
const result: Record<string, string> = {
  "#sourcing-denied": "مجوز اتصال صادر نشد.",
  "#sourcing-failed": "اتصال به لینکدین ناموفق بود.",
};
const message = (e: unknown) => {
  const status = (e as { status?: number })?.status;
  return (
    (status &&
      (
        {
          403: "اجازه انجام این کار را ندارید. دسترسی استخر را بررسی کنید.",
          413: "حجم ورودی بیش از حد مجاز است.",
          422: "قالب یا فیلدهای ورودی معتبر نیست. نوع و مقدار فیلدها را بررسی کنید.",
          429: "درخواست‌های زیادی ثبت شده است. کمی بعد دوباره تلاش کنید.",
        } as Record<number, string>
      )[status]) ||
    (e instanceof Error && /[آ-ی]/.test(e.message)
      ? e.message
      : "پاسخ معتبر دریافت نشد. اتصال و ورودی‌های اخیر را بررسی کنید.")
  );
};

function Workspace({
  pool,
  scope,
  connected,
  lock,
}: {
  lock: (b: boolean) => void;
  pool: string;
  scope: string;
  connected: boolean;
}) {
  const cache = useQueryClient();
  const [kind, setKind] = useState("pdf");
  const [input, setInput] = useState<File | string | null>(null);
  const [id, setId] = useState("");
  const [own, setOwn] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [before, setBefore] = useState("");
  const [notice, setNotice] = useState("");
  const [review, setReview] = useState(false),
    [progress, setProgress] = useState<number | null>(null);
  const [warning, setWarning] = useState("");
  const sending = useRef(false),
    controller = useRef<AbortController | null>(null);
  const resultBox = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const prefix = ["sourcing", scope, pool];
  const recent = useQuery({
    queryKey: [...prefix, "recent", before],
    queryFn: ({ signal }) =>
      apiRequest<ImportPage>(
        base + "?pool_id=" + pool + (before ? "&before=" + before : ""),
        { signal },
      ),
    refetchInterval: (q) =>
      q.state.data?.items.some((j) => active(j.state)) ? 4000 : false,
  });
  const detail = useQuery({
    queryKey: [...prefix, "detail", id],
    enabled: !!id,
    queryFn: ({ signal }) => importJob(id + "/", "GET", undefined, signal),
    staleTime: 1000,
    retry: 1,
    gcTime: 0,
    refetchInterval: (q) =>
      q.state.status === "error"
        ? false
        : active(q.state.data?.state ?? "")
          ? 2200
          : false,
  });
  const job = detail.data;
  useEffect(() => {
    if (!job) return;
    if (!active(job.state)) {
      for (const key of [
        ["sourcing", scope, pool, "recent"],
        ["analytics", "sources"],
        ["directory", scope, pool],
        ["pools", scope],
        ["pool-crm", scope, pool],
      ])
        void cache.invalidateQueries({ queryKey: key });
    }
    if (job.state !== "conflict") setReview(false);
    if (job.state === "merged") resultBox.current?.focus();
  }, [job?.job_id, job?.state, cache, scope, pool]);
  useEffect(() => {
    if (warning || error)
      document.querySelector<HTMLElement>(".li-modal .li-warning")?.focus();
  }, [warning, error, busy]);
  const previous = useRef("");
  useEffect(() => {
    const rev = job?.conflict?.revision || "";
    if (rev && previous.current && previous.current !== rev && review)
      setWarning(
        "اطلاعات تغییر کرد. انتخاب‌های قبلی پاک شدند. نسخه تازه را بررسی کنید.",
      );
    previous.current = rev;
  }, [job?.conflict?.revision, review]);
  useEffect(() => {
    if (!job?.conflict || detail.isError) return;
    if (review) return;
    opener.current?.focus({ preventScroll: true });
  }, [review, job?.conflict?.revision, detail.isError]);

  async function run(
    action: () => Promise<ImportJob | undefined>,
    sent = false,
  ) {
    if (sending.current) return;
    sending.current = true;
    lock(true);
    setBusy(true);
    setError("");
    setWarning("");
    setNotice("");
    try {
      const updated = await action();
      if (updated) {
        await cache.cancelQueries({
          queryKey: [...prefix, "detail", updated.job_id],
        });
        cache.setQueryData([...prefix, "detail", updated.job_id], updated);
        if (updated.conflict) setReview(true);
        setId(updated.job_id);
        if (sent) {
          setOwn(updated.job_id);
          setBefore("");
        } else if (updated.state === "completed")
          setNotice("پرونده مشابهی پیدا نشد.");
      } else {
        const check = await detail.refetch();
        if (check.isError)
          setError("نتیجهٔ ثبت مشخص نیست. وضعیت ورودی را به‌روزرسانی کنید.");
      }
      await cache.invalidateQueries({ queryKey: [...prefix, "recent"] });
      void cache.invalidateQueries({ queryKey: ["analytics", "sources"] });
    } catch (e) {
      setError(
        e instanceof Error && e.name === "AbortError"
          ? "ارسال در مرورگر متوقف شد. اگر درخواست ثبت شده، آن را در ورودی‌های اخیر لغو کنید."
          : message(e),
      );
      if ((e as { status?: number })?.status === 409 && review)
        setWarning("نسخهٔ پرونده تغییر کرده است. وضعیت تازه را بررسی کنید.");
      if (id && !sent) await detail.refetch();
      else void recent.refetch();
    } finally {
      sending.current = false;
      lock(false);
      setBusy(false);
      setProgress(null);
      controller.current = null;
    }
  }
  const send = () =>
    run(() => {
      if (kind !== "pdf") return submit(pool, kind, input);
      controller.current = new AbortController();
      setProgress(0);
      return submit(pool, kind, input, controller.current.signal, setProgress);
    }, true);
  return (
    <div className="li-work">
      <div className="source-box li-import">
        <h3 className="font-bold">
          <FileInput size={18} aria-hidden />
          ورود پروفایل لینکدین
        </h3>
        <label className="grid gap-2">
          روش ورود
          <select
            className="candidate-field"
            value={kind}
            disabled={busy}
            onChange={(e) => {
              setKind(e.target.value);
              setInput(null);
              setOwn("");
              setError("");
            }}
          >
            {Object.entries(methods).map(([k, title]) => (
              <option key={k} value={k} disabled={k === "api" && !connected}>
                {title}
                {k === "api" && !connected ? " (غیرفعال)" : ""}
              </option>
            ))}
          </select>
        </label>
        {kind === "pdf" ? (
          <ImportFile
            file={input instanceof File ? input : null}
            disabled={busy}
            select={(file) => {
              setInput(file);
              setOwn("");
              setError("");
            }}
          />
        ) : kind === "json" ? (
          <label className="grid gap-2">
            داده پروفایل با قالب JSON
            <textarea
              dir="ltr"
              spellCheck={false}
              rows={6}
              disabled={busy}
              className="candidate-field font-mono li-json"
              autoComplete="off"
              placeholder={'{"full_name":"…","skills":[]}'}
              value={typeof input === "string" ? input : ""}
              onChange={(e) => {
                setInput(e.target.value);
                setOwn("");
              }}
            />
            <span className="text-xs text-muted">
              فقط شیء پروفایل، شامل فیلدهایی مانند <bdi>full_name</bdi> و{" "}
              <bdi>skills</bdi>
            </span>
          </label>
        ) : (
          <p>
            {connected
              ? "تنها اطلاعات مجاز حساب شخصی متصل وارد می‌شود."
              : "ابتدا به لینکدین متصل شوید."}
          </p>
        )}
        {typeof input==="string"&&input.trim()&&<button type="button" className="source-link" disabled={busy} onClick={()=>{
          try{const parsed=JSON.parse(input);if(!parsed||Array.isArray(parsed)||typeof parsed!=="object")throw Error();
          setInput(JSON.stringify(parsed,null,2));setOwn("")}catch{setOwn("ساختار JSON معتبر نیست. کلیدها و نشانه‌های نقل‌قول را بررسی کنید.")}
        }}>مرتب‌سازی JSON</button>}
        <p className="text-sm text-muted">
          فقط اطلاعاتی را وارد کنید که اجازه پردازش آن را دارید. ورود پروفایل به
          معنی دریافت رضایت کارجو نیست.
        </p>
        <button
          className="source-action"
          disabled={busy || (kind === "api" ? !connected : !input)}
          onClick={send}
        >
          {progress !== null ? "در حال ارسال…" : "ثبت پروفایل"}
        </button>
        {progress !== null && (
          <div className="li-transfer">
            <progress aria-label="ارسال فایل" max={100} value={progress} />
            <span role="status">
              {progress === 100
                ? "در انتظار پاسخ سرور"
                : progress.toLocaleString("fa-IR") + "٪"}
            </span>
            <button
              className="source-link"
              onClick={() => controller.current?.abort()}
            >
              توقف ارسال
            </button>
          </div>
        )}
      </div>
      <div className="min-w-0 space-y-5">
        {error && (
          <p role="alert" className="text-red-700 dark:text-red-300">
            {error}
          </p>
        )}
        {notice && <p role="status">{notice}</p>}
        {id && (
          <div className="source-box">
            <div className="flex items-center justify-between gap-2">
              <h3 tabIndex={-1} ref={resultBox} className="font-bold">
                پیگیری ورود <bdi>{id.slice(0, 8)}</bdi>
              </h3>
              <button
                className="source-link"
                onClick={() => void detail.refetch()}
              >
                به‌روزرسانی
              </button>
            </div>
            {detail.isError ? (
              <p role="alert">{message(detail.error)}</p>
            ) : !job ? (
              <p role="status">در حال دریافت…</p>
            ) : (
              <>
                <p role="status">
                  {states[job.state]} · {methods[job.kind]} ·{" "}
                  {job.attempts.toLocaleString("fa-IR")} تلاش
                </p>
                {active(job.state) && (
                  <>
                    <progress
                      className="w-full accent-teal-700"
                      aria-label="پردازش ورودی"
                    />
                    {job.can_cancel && (
                      <button
                        disabled={busy}
                        className="source-link"
                        onClick={() =>
                          run(async () => {
                            await apiRequest(base + id + "/cancel/", {
                              method: "POST",
                            });
                            setNotice("پردازش لغو شد.");
                            return undefined;
                          })
                        }
                      >
                        لغو پردازش
                      </button>
                    )}
                  </>
                )}
                {job.state === "failed" && (
                  <>
                    <p>
                      {job.error_code === "invalid_document"
                        ? "فایل خوانا نیست. از نسخه متنی پروفایل استفاده کنید."
                        : "پردازش کامل نشد. برای تلاش مجدد ورودی را دوباره ارسال کنید."}
                    </p>
                    {own === id && (
                      <button
                        className="source-link"
                        disabled={busy || (kind === "api" && !connected)}
                        onClick={send}
                      >
                        تلاش مجدد
                      </button>
                    )}
                  </>
                )}
                {["completed", "conflict", "merged"].includes(job.state) && (
                  <p className="text-sm text-muted">
                    رضایت ورودی در انتظار تأیید است. مقادیر خصوصی پنهان هستند.
                  </p>
                )}
                {(job.preview || job.merge?.fields) && (
                  <div className="flex flex-wrap gap-2">
                    {(job.preview?.fields ?? job.merge?.fields ?? []).map(
                      (k) => (
                        <span
                          className="rounded-full bg-wash px-3 py-1"
                          key={k}
                        >
                          {labels[k]}{" "}
                          {job.preview?.counts[k]?.toLocaleString("fa-IR")}
                        </span>
                      ),
                    )}
                  </div>
                )}
                {job.merge?.blocked && (
                  <p role="alert">پروندهٔ مقصد دیگر در دسترس نیست.</p>
                )}
                {job.state === "completed" && (
                  <button
                    className="source-link"
                    disabled={busy}
                    onClick={() =>
                      run(() => importJob(id + "/review/", "POST"))
                    }
                  >
                    بررسی دوباره موارد مشابه
                  </button>
                )}
                {job.conflict && (
                  <>
                    <button
                      ref={opener}
                      className="source-action"
                      disabled={busy}
                      onClick={() => {
                        setWarning("");
                        setError("");
                        setReview(true);
                      }}
                    >
                      مقایسه و ادغام
                    </button>
                    {review && (
                      <Dialog
                        title="مقایسه و ادغام پروفایل‌ها"
                        className="li-modal"
                        busy={busy}
                        onClose={() => setReview(false)}
                      >
                        {(warning || error) && (
                          <p tabIndex={-1} className="li-warning" role="alert">
                            {warning || error}
                          </p>
                        )}
                        <ConflictReview
                          key={job.conflict.revision}
                          busy={busy}
                          conflict={job.conflict}
                          confirm={(data) =>
                            run(async () => {
                              await apiRequest("/candidates/merge/", {
                                method: "POST",
                                body: JSON.stringify({ job_id: id, ...data }),
                              });
                              return undefined;
                            })
                          }
                        />
                      </Dialog>
                    )}
                  </>
                )}
              </>
            )}
          </div>
        )}
        <div className="source-box">
          <div className="flex items-center justify-between">
            <h3 className="font-bold">ورودی‌های اخیر استخر</h3>
            <button
              className="source-link"
              onClick={() => void recent.refetch()}
            >
              تازه‌سازی فهرست
            </button>
          </div>
          {recent.isError ? (
            <p role="alert">{message(recent.error)}</p>
          ) : recent.isLoading ? (
            <p role="status">در حال دریافت…</p>
          ) : !recent.data?.items.length ? (
            <EmptyState
              icon={History}
              title="ورودی فعالی در این استخر وجود ندارد."
            >
              <p>پس از ثبت پروفایل، وضعیت پردازش را اینجا ببینید.</p>
            </EmptyState>
          ) : (
            recent.data.items.map((j) => (
              <button
                key={j.job_id}
                disabled={busy}
                aria-pressed={id === j.job_id}
                className="li-item flex w-full flex-wrap justify-between gap-2 border-t border-rule py-3 text-start hover:bg-wash aria-pressed:bg-wash"
                onClick={() => {
                  setReview(false);
                  setId(j.job_id);
                  setError("");
                  setNotice("");
                }}
              >
                <span>
                  {methods[j.kind]} · <bdi>{j.job_id.slice(0, 8)}</bdi>
                </span>
                <time className="text-muted">
                  {new Date(j.created_at).toLocaleString("fa-IR")}
                </time>
                <span data-state={j.state}>{states[j.state]}</span>
              </button>
            ))
          )}
          {before && (
            <button className="source-link" onClick={() => setBefore("")}>
              جدیدترین
            </button>
          )}
          {recent.data?.next && (
            <button
              className="source-link"
              onClick={() => setBefore(recent.data?.next || "")}
            >
              قدیمی‌تر
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default function Sourcing() {
  const viewer = useAppSelector((s) => s.auth.user);
  const scope = viewer?.tenant_id + "/" + viewer?.id;
  const [locked, lock] = useState(false);
  const cache = useQueryClient();
  const [selected, setSelected] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(result[location.hash] ?? "");
  const [profile, setProfile] = useState<{
    name?: string;
    first_name?: string;
    last_name?: string;
    email?: string;
  }>();
  const list = useQuery({ queryKey: ["pools", scope], queryFn: () => pools() });
  const connection = useQuery({
    queryKey: ["linkedin", scope],
    refetchInterval: 30000,
    retry: 1,
    queryFn: ({ signal }) =>
      apiRequest<Connection>(integration + "status/", { signal }),
  });
  const current = connection.isError ? undefined : connection.data;
  useEffect(() => {
    if (!current?.configured || current.status !== "connected")
      setProfile(undefined);
  }, [current?.status, current?.configured]);
  const pool = selected
    ? list.data?.find((p) => p.id === selected)?.id
    : list.data?.[0]?.id;
  useEffect(() => {
    if (!selected && list.data?.length) setSelected(list.data[0].id);
  }, [selected, list.data]);
  async function change(action: string) {
    setBusy(true);
    setError("");
    setProfile(undefined);
    try {
      if (action === "pool") {
        const created = await apiRequest<Pool>("/talent-pools/", {
          method: "POST",
          body: JSON.stringify({ name: name.trim() }),
        });
        await cache.cancelQueries({ queryKey: ["pools", scope], exact: true });
        cache.setQueryData<Pool[]>(["pools", scope], (old) => [
          created,
          ...(old ?? []).filter((p) => p.id !== created.id),
        ]);
        void cache.invalidateQueries({ queryKey: ["pools", scope] });
        void cache.invalidateQueries({ queryKey: ["campaign-pools", scope] });
        setSelected(created.id);
        setName("");
      } else if (action === "preview") {
        setProfile(await apiRequest(integration + "profile/"));
      } else if (action === "connect") {
        await apiRequest(integration + "connect/?mode=browser");
        location.assign("/api/v1/integrations/linkedin/launch/");
      } else {
        await apiRequest(integration + action + "/", {
          method: action === "disconnect" ? "DELETE" : "POST",
        });
        await connection.refetch();
      }
    } catch (e) {
      setError(message(e));
      void connection.refetch();
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="imports-view space-y-6 text-sm text-ink" dir="rtl">
      <div className="source-box li-connect" data-off={current?.configured===false}>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="li-title">
            <Linkedin size={23} aria-hidden />
            <h2>اتصال شخصی لینکدین</h2>
            <p
              data-connected={
                current?.configured && current.status === "connected"
              }
              role="status"
            >
              {current
                ? !current.configured
                  ? "اتصال در دسترس نیست"
                  : (statusNames[current.status] ?? "نیازمند اتصال مجدد")
                : connection.isError
                  ? "وضعیت اتصال در دسترس نیست"
                  : "در حال بررسی…"}
              {current?.expires_at &&
                " · انقضا " +
                  new Date(current.expires_at).toLocaleString("fa-IR")}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {current?.configured && current.status === "connected" && (
              <button
                className="source-link"
                disabled={busy}
                onClick={() =>
                  profile ? setProfile(undefined) : change("preview")
                }
              >
                {profile ? "پنهان کردن پروفایل" : "پیش‌نمایش حساب من"}
              </button>
            )}
            {current?.configured && (
              <button
                disabled={busy}
                className="source-action"
                onClick={() => change("connect")}
              >
                {current.status === "disconnected"
                  ? "اتصال به لینکدین"
                  : "اتصال مجدد"}
              </button>
            )}
            {current?.refresh_available && current.configured && (
              <button
                className="source-link"
                disabled={busy}
                onClick={() => change("refresh")}
              >
                تمدید دسترسی
              </button>
            )}
            {current && current.status !== "disconnected" && (
              <button
                className="source-link"
                disabled={busy}
                onClick={() => change("disconnect")}
              >
                قطع اتصال
              </button>
            )}
            <button
              className="source-link"
              disabled={connection.isFetching}
              onClick={() => void connection.refetch()}
            >
              <RefreshCw size={15} aria-hidden />
              بررسی وضعیت
            </button>
          </div>
        </div>
        {current && !current.configured && (
          <p className="text-muted">
            اتصال سرویس روی سرور تنظیم نشده است. ورود با فایل و داده ساختاریافته
            فعال است.
          </p>
        )}
        {current?.configured && current.status === "connected" && profile && (
          <div role="status" className="rounded-lg bg-wash p-4">
            <p>
              {profile.name ||
                [profile.first_name, profile.last_name]
                  .filter(Boolean)
                  .join(" ") ||
                "نام در دسترس نیست"}
            </p>
            <bdi>{profile.email || "ایمیل در دسترس نیست"}</bdi>
            <p>
              این پیش‌نمایش فقط برای صاحب حساب است و در استخر ذخیره نشده است.
            </p>
          </div>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid min-w-0 w-full gap-2 md:flex-1">
          استخر مقصد
          <select
            className="candidate-field"
            disabled={locked || busy || !list.data?.length}
            value={pool || ""}
            onChange={(e) => setSelected(e.target.value)}
          >
            {!pool && !!list.data?.length && (
              <option value="">استخر دیگری انتخاب کنید</option>
            )}
            {!list.data?.length && (
              <option value="">
                {list.isLoading ? "در حال دریافت…" : "استخر فعال ندارید"}
              </option>
            )}
            {list.data?.map((p) => (
              <option value={p.id} key={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <form
          className="flex w-full min-w-0 flex-wrap items-end gap-2 md:w-auto"
          onSubmit={(e) => {
            e.preventDefault();
            if (!locked && !busy && name.trim()) void change("pool");
          }}
        >
          <label className="grid min-w-0 flex-1 gap-2">
            نام استخر جدید
            <input
              className="candidate-field"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
          </label>
          <button
            className="source-link"
            disabled={locked || busy || !name.trim()}
          >
            <FolderPlus size={16} aria-hidden />
            ساخت استخر
          </button>
        </form>
      </div>
      {list.isError && (
        <p role="alert">
          فهرست استخرها دریافت نشد.{" "}
          <button onClick={() => void list.refetch()}>تلاش مجدد</button>
        </p>
      )}
      {!pool && !list.isLoading && !list.isError && (
        <EmptyState icon={FolderPlus} title="برای شروع یک استخر بسازید">
          <p>
            نام استخر را در فرم بالا وارد کنید تا امکان ثبت پروفایل فعال شود.
          </p>
        </EmptyState>
      )}
      {pool && (
        <Workspace
          lock={lock}
          key={pool}
          pool={pool}
          scope={scope}
          connected={!!current?.configured && current.status === "connected"}
        />
      )}
    </section>
  );
}
