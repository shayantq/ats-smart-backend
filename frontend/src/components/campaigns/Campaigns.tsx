import { useEffect, useState, useRef } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";
import { pools } from "../../services/sourcingApi";
import type { Job } from "../../types/job";

import { collect } from "../../services/poolApi";
import { Button, Dialog, EmptyState } from "../WorkspaceUI";
import {
  Mail,
  UsersRound,
  Plus,
  CalendarClock,
  Sparkles,
  ArrowRight,
  Search,
  Eye,
  Save,
  Send,
  Smartphone,
  Monitor,
  RefreshCw,
  ChartNoAxesCombined,
  PencilLine,
} from "lucide-react";
import "./campaign.css";

const base = "/campaigns/";
type Audience = {
  tags?: string[];
  pools: string[];
  skills: string[];
  sources: string[];
  min_years: number;
  job_id: string | null;
};
type Draft = {
  name: string;
  subject: string;
  body: string;
  theme: string;
  audience: Audience;
};
type RecordRow = {
  id: string;
  content: Draft;
  state: string;
  revision: number;
  version: number;
  scheduled_at: string | null;
};
type Counts = {
  total: number;
  registered: number;
  sourced: number;
  audience_version: string;
};
type Preview = { subject: string; html: string; audience: Counts };
type Recipient = {
  id: string;
  state: string;
  source: string;
  kind: string;
  attempts: number;
  events: Record<string, number> | null;
};
type Stats = {
  groups: Group[];
  total: number;
  state: string;
  enabled: boolean;
  metrics: {
    accepted: number;
    delivered: number;
    applied: number;
    hired: number;
    trackable: number;
    invited: number;
    scheduled: number;
  };
  trend: { day: string | null; kind: string; people: number; total: number }[];
};
type Group = { state: string; total: number; kind: string };
type Page<T> = { items: T[]; next: string | null };
const labels: Record<string, string> = {
  draft: "پیش‌نویس",
  approved: "تأیید شده",
  scheduled: "زمان‌بندی شده",
  running: "در حال اجرا",
  paused: "متوقف",
  cancelled: "لغو شده",
  completed: "پایان‌یافته",
  pending: "در انتظار",
  claimed: "در دست پردازش",
  sent: "پذیرفته‌شده توسط سرور ایمیل",
  open: "بارگذاری تصویر",
  click: "کلیک",
  unsubscribe: "لغو اشتراک",
  bounce: "برگشتی",
  delivered: "تحویل‌شده",
  failed: "ناموفق",
  uncertain: "نامشخص",
  suppressed: "عدم مجوز",
  registered: "ثبت‌نامی",
  sourced: "جذب مستقیم",
  linkedin: "لینکدین",
  manual: "دستی",
  portal: "پورتال",
  silver_medalist: "منتخب پیشین",
  referral: "معرفی",
  unknown: "نامشخص",
};
const transitions: Record<string, string> = {
  approve: "تأیید محتوا و مخاطبان",
  schedule: "ثبت زمان ارسال",
  pause: "توقف موقت",
  resume: "ادامهٔ کمپین",
  cancel: "لغو کمپین",
};
const initial: Draft = {
  name: "",
  subject: "",
  body: "",
  theme: "teal",
  audience: { pools: [], skills: [], sources: [], min_years: 0, job_id: null },
};
const input = "cm-field",
  btn = "ui-button",
  primary = "ui-button primary",
  box = "cm-block";
function useSettled(value: string) {
  const [text, set] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => set(value), 350);
    return () => clearTimeout(timer);
  }, [value]);
  return text;
}
export function templateIssue(subject: string, body: string) {
  if (!subject.trim() || !body.trim()) return "موضوع و متن پیام را کامل کنید.";
  if (/[<>\r\n]/.test(subject)) return "در موضوع فقط متن و متغیر مجاز است.";
  const unbound = (subject + " " + body).replace(
    /\{\{(name|job|organization)\}\}/g,
    "",
  );
  if (/[{}]/.test(unbound))
    return "متغیر نامعتبر است. نام مخاطب، سازمان یا عنوان آگهی را از ابزار درج انتخاب کنید.";
  const stack: string[] = [];
  const rest = body.replace(/<\/?(?:p|br|strong|em|ul|ol|li|h2)>/g, (tag) => {
    if (tag === "<br>") return "";
    if (tag[1] === "/") return stack.pop() === tag.slice(2, -1) ? "" : "<";
    stack.push(tag.slice(1, -1));
    return "";
  });
  if (stack.length || /[<>]/.test(rest) || !rest.trim())
    return "تنها از برچسب‌های مجاز و متوازن، بدون ویژگی و همراه متن استفاده کنید.";
  if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u202a-\u202e]/.test(unbound))
    return "نویسهٔ کنترلی نامعتبر است. متن را پاک‌سازی کنید.";
  return "";
}
const num = (n: number) => n.toLocaleString("fa-IR");
const sourceName = (s: string) =>
  Object.prototype.hasOwnProperty.call(labels, s) ? labels[s] : s;
const toggle = (v: string[], x: string) =>
  v.includes(x) ? v.filter((y) => y !== x) : [...v, x];
const post = <T,>(url: string, value: unknown, method = "POST") =>
  apiRequest<T>(url, { method, body: JSON.stringify(value) });

function Report({
  row,
  scope,
  visible,
}: {
  row: RecordRow;
  scope: string;
  visible: boolean;
}) {
  const url = base + row.id + "/";
  const key = ["campaign-report", scope, row.id, row.revision];
  const [status, setStatus] = useState("");
  const [event, setEvent] = useState("");
  const detail = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (status || event) detail.current?.scrollIntoView?.({ block: "nearest" });
  }, [status, event]);
  const stats = useQuery({
    queryKey: key,
    queryFn: () => apiRequest<Stats>(url + "statistics/"),
    refetchInterval: !visible ? false : row.state === "running" ? 5000 : 15000,
  });
  const list = useInfiniteQuery({
    queryKey: [...key, "people", status, event],
    initialPageParam: "",
    refetchInterval: visible ? 15000 : false,
    queryFn: ({ pageParam }) =>
      apiRequest<Page<Recipient>>(
        url +
          "recipients/?status=" +
          status +
          "&engagement=" +
          event +
          (pageParam ? "&cursor=" + pageParam : ""),
      ),
    getNextPageParam: (p) => p.next ?? undefined,
  });
  const history = useQuery({
    queryKey: [...key, "history"],
    queryFn: () =>
      apiRequest<{ version: number; content: Draft }[]>(url + "versions/"),
  });
  if (stats.isError || list.isError || history.isError)
    return (
      <p role="alert">
        گزارش دریافت نشد.{" "}
        <Button
          onClick={() => {
            void stats.refetch();
            void list.refetch();
            void history.refetch();
          }}
        >
          تلاش دوباره
        </Button>
      </p>
    );
  if (!stats.data) return <p role="status">دریافت گزارش…</p>;
  const { metrics, groups, total, state, trend } = stats.data;
  const remaining = groups.reduce(
    (n, g) => n + (["pending", "claimed"].includes(g.state) ? g.total : 0),
    0,
  );
  const totals = trend.filter((e) => !e.day);
  const daily = trend.filter((e) => e.day);
  const peak = Math.max(1, ...daily.map((e) => e.total));
  return (
    <section className={box}>
      <h3 className="font-bold">گزارش مخاطبان · {num(stats.data.total)} نفر</h3>
      <div className="cm-states">
        {[
          ...new Set([
            "pending",
            "claimed",
            "sent",
            "failed",
            "uncertain",
            ...groups.map((g) => g.state),
          ]),
        ].map((k) => (
          <button
            key={k}
            aria-pressed={status === k}
            onClick={() => {
              setStatus(k === status ? "" : k);
              setEvent("");
            }}
          >
            {labels[k]}{" "}
            <strong>
              {num(
                groups
                  .filter((g) => g.state === k)
                  .reduce((a, b) => a + b.total, 0),
              )}
            </strong>
          </button>
        ))}
      </div>
      {total > 0 && (
        <>
          <p role="status">
            {labels[state]} · تعیین تکلیف {num(total - remaining)} از{" "}
            {num(total)} گیرنده
          </p>
          <progress
            className="w-full"
            aria-label="پیشرفت پردازش"
            max={total}
            value={total - remaining}
          />
          {metrics.scheduled > 0 && (
            <p>
              از گیرندگان در انتظار، موعد ارسال برای {num(metrics.scheduled)}{" "}
              نفر هنوز نرسیده است.
            </p>
          )}
          {!stats.data.enabled && <p>ارسال گروهی در این محیط غیرفعال است.</p>}
          <div className="cm-analysis">
            <div>
              {" "}
              <h4 className="font-bold">
                تعامل مشاهده‌شده · {num(metrics.trackable)} پیام با مجوز رهگیری
              </h4>
              <p className="text-sm text-muted">
                تصاویر و پیوندها ممکن است خودکار بارگیری شوند. این اعداد تعامل
                انسانی را تأیید نمی‌کنند.
              </p>
              <div className="cm-engage">
                {["open", "click", "unsubscribe", "bounce"].map((k) => {
                  const x = totals.find((e) => e.kind === k);
                  return (
                    <button
                      key={k}
                      className={btn}
                      aria-pressed={event === k}
                      onClick={() => {
                        setStatus("");
                        setEvent(k === event ? "" : k);
                      }}
                    >
                      <strong>
                        {labels[k]} · {num(x?.people ?? 0)} نفر
                      </strong>
                      <span aria-hidden="true" className="cm-track">
                        <span
                          style={{
                            width: (100 * (x?.people ?? 0)) / total + "%",
                          }}
                        />
                      </span>
                      <span><span className="block">{num(x?.total ?? 0)} رویداد</span><small>{((x?.people??0)/total).toLocaleString("fa",{style:"percent",maximumFractionDigits:1})} از کل</small></span>
                    </button>
                  );
                })}
              </div>
            </div>
            <div>
              <h4>از ارسال تا استخدام</h4>
              {(
                [
                  ["پذیرش سرور ایمیل", metrics.accepted],
                  ["تحویل تأییدشده", metrics.delivered],
                  ["ثبت درخواست با دعوت", metrics.applied],
                  ["استخدام", metrics.hired],
                ] as const
              ).map(([label, n]) => (
                <div key={label} className="cm-funnel">
                  <span>{label}</span>
                  <strong>{num(n)}</strong>
                </div>
              ))}
              <p>
                تحویل فقط با تأیید سرویس ایمیل ثبت می‌شود. ثبت درخواست و استخدام
                به دعوت همین کمپین وابسته‌اند.
              </p>
              {metrics.invited > 0 && (
                <div className="space-y-2 rounded-xl bg-wash p-3">
                  <h4>قیف تبدیل دعوت‌ها</h4>
                  {(
                    [
                      ["دعوت پیوندشده", metrics.invited],
                      ["ثبت درخواست", metrics.applied],
                      ["استخدام", metrics.hired],
                    ] as const
                  ).map(([label, n]) => (
                    <div className="text-sm" key={label}>
                      {label} · {num(n)} نفر ·{" "}
                      {(n / metrics.invited).toLocaleString("fa-IR", {
                        style: "percent",
                        maximumFractionDigits: 1,
                      })}
                      <div
                        className="mt-1 h-2 rounded bg-teal-600"
                        style={{
                          width:
                            Math.min(100, (n * 100) / metrics.invited) + "%",
                        }}
                      />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>{" "}
          {daily.length > 0 && (
            <div className="cm-daily">
              <h4>
                روند روزانه به وقت تهران · انتخاب هر نوار، نوع تعامل را فیلتر
                می‌کند
              </h4>
              {daily.map((e) => (
                <button
                  key={e.day! + e.kind}
                  className="cm-day"
                  onClick={() => {
                    setEvent(e.kind);
                    setStatus("");
                  }}
                >
                  {new Date(e.day! + "T00:00:00").toLocaleDateString("fa-IR")} ·{" "}
                  {labels[e.kind]} · {num(e.total)} رویداد برای {num(e.people)}{" "}
                  نفر
                  <div
                    className="cm-bar"
                    style={{ width: (100 * e.total) / peak + "%" }}
                  />
                </button>
              ))}
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <label>
              وضعیت ارسال
              <select
                className={input}
                value={status}
                onChange={(e) => setStatus(e.target.value)}
              >
                <option value="">همه</option>
                {[
                  ...new Set([
                    "pending",
                    "claimed",
                    "sent",
                    "failed",
                    "uncertain",
                    ...groups.map((g) => g.state),
                  ]),
                ].map((s) => (
                  <option key={s} value={s}>
                    {labels[s]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              نوع تعامل
              <select
                className={input}
                value={event}
                onChange={(e) => setEvent(e.target.value)}
              >
                <option value="">همه</option>
                {["open", "click", "unsubscribe", "bounce", "delivered"].map(
                  (s) => (
                    <option key={s} value={s}>
                      {labels[s]}
                    </option>
                  ),
                )}
              </select>
            </label>
          </div>
        </>
      )}
      {!stats.data.total && (
        <p className="text-sm text-muted">
          فهرست نهایی پس از تأیید ثبت می‌شود.
        </p>
      )}
      <details ref={detail} open={!!(status || event)}>
        <summary className="cursor-pointer">وضعیت هر گیرنده</summary>
        <p className="text-muted">
          فیلترها فقط روی فهرست زیر اعمال می‌شوند. آمار بالا مربوط به کل کمپین
          است.
        </p>
        {list.isPending && <p role="status">دریافت گیرندگان…</p>}
        {list.data?.pages[0].items.length === 0 && (
          <p>گیرنده‌ای با این شرایط وجود ندارد.</p>
        )}
        {list.data?.pages
          .flatMap((p) => p.items)
          .map((r) => (
            <div
              key={r.id}
              className="flex flex-wrap justify-between gap-2 border-b border-rule py-2 text-sm"
            >
              <span>
                {num(r.attempts)} تلاش{" "}
                {Object.entries(r.events ?? {}).map(
                  ([k, v]) => " · " + labels[k] + " " + num(v),
                )}
              </span>
              <bdi>{r.id.slice(0, 8)}</bdi>
              <span>
                {labels[r.kind]} · <bdi>{sourceName(r.source)}</bdi>
              </span>
              <span>{labels[r.state]}</span>
            </div>
          ))}
        {list.hasNextPage && (
          <button className={btn} onClick={() => void list.fetchNextPage()}>
            گیرندگان بیشتر
          </button>
        )}
      </details>
      <details>
        <summary className="cursor-pointer">تاریخچهٔ نسخه‌ها</summary>
        {history.data?.map((v) => (
          <div
            className="break-words border-b border-rule py-3"
            key={v.version}
          >
            <strong>
              نسخهٔ {num(v.version)} · {v.content.subject}
            </strong>
            <p className="whitespace-pre-wrap">{v.content.body}</p>
          </div>
        ))}
      </details>
    </section>
  );
}

export default function Campaigns({
  scope,
  jobs,
  visible = true,
}: {
  scope: string;
  jobs: Job[];
  visible?: boolean;
}) {
  const recipientRef = useRef<HTMLFieldSetElement>(null),
    messageRef = useRef<HTMLFieldSetElement>(null),
    previewRef = useRef<HTMLFieldSetElement>(null);
  const [term, search] = useState(""),
    [filter, filterBy] = useState(""),
    [mobile, resize] = useState(false),
    [conflict, stale] = useState(false),
    [showMessage, toggleMessage] = useState(false);
  const query = useSettled(term.trim());
  const body = useRef<HTMLTextAreaElement>(null),
    subject = useRef<HTMLInputElement>(null),
    field = useRef<"subject" | "body">("body"),
    guard = useRef(false);
  const [row, setRow] = useState<RecordRow>();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(initial);
  const [skills, setSkills] = useState("");
  const [ready,setReady]=useState(false);
  const [preview, setPreview] = useState<Preview>();
  const [date, setDate] = useState("");
  const [busy, setBusy] = useState(false);
  const alertRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (error && visible) alertRef.current?.focus();
  }, [error, visible]);
  const [notice, setNotice] = useState("");
  const [confirm, setConfirm] = useState("");
  const [goal, setGoal] = useState("opportunities");
  const [tone, setTone] = useState("formal");
  const [idea, setIdea] = useState<{ subject: string; body: string }>();
  const groups = useQuery({
    queryKey: ["campaign-pools", scope],
    queryFn: () => pools(),
  });
  const sources = useQuery({
    queryKey: ["campaign-sources", scope],
    queryFn: () => apiRequest<string[]>(base + "sources/"),
  });
  const tags = useQuery({
    queryKey: ["tags", scope],
    enabled: visible && editing,
    queryFn: ({ signal }) =>
      collect<{ id: string; name: string }>("/candidate-tags/", signal),
  });
  const list = useInfiniteQuery({
    queryKey: ["campaign-list", scope, query, filter],
    initialPageParam: "",
    refetchInterval: !visible || editing ? false : 15000,
    queryFn: ({ pageParam }) =>
      apiRequest<Page<RecordRow>>(
        base +
          (pageParam || filter || query
            ? "?search=" +
              encodeURIComponent(query) +
              "&status=" +
              filter +
              (pageParam ? "&cursor=" + pageParam : "")
            : ""),
      ),
    getNextPageParam: (p) => p.next ?? undefined,
  });
  const audience = draft.audience;
  const locked = row !== undefined && row.state !== "draft";
  const segmentKey = JSON.stringify(audience),
    stable = useSettled(segmentKey);
  const canCount =
    visible &&
    editing &&
    !locked &&
    !!audience.pools.length &&
    stable === segmentKey;
  const counter = useQuery({
    queryKey: ["campaign-count", scope, stable],
    enabled: canCount,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      apiRequest<Counts>(base + "audience/", {
        method: "POST",
        body: stable,
        signal,
      }),
    refetchInterval: canCount ? 30000 : false,
  });
  const counts =
    canCount && !counter.isError && !counter.isFetching
      ? counter.data
      : undefined;
  const live = useQuery({
    queryKey: ["campaign-live", scope, row?.id],
    enabled:
      visible &&
      editing &&
      locked &&
      !!row &&
      ["scheduled", "running"].includes(row.state),
    queryFn: () => apiRequest<RecordRow>(base + row!.id + "/"),
    refetchInterval: 5000,
  });
  useEffect(() => {
    const data = live.data;
    if (
      data &&
      row &&
      data.id === row.id &&
      !busy &&
      (data.revision > row.revision ||
        (data.revision === row.revision &&
          row.state === "scheduled" &&
          data.state === "running"))
    ) {
      setRow(data);
      setConfirm("");
    }
  }, [live.data, row, busy]);
  function open(item?: RecordRow) {
    setEditing(true);
    stale(false);
    toggleMessage(false);
    field.current = "body";
    setRow(item);
    setDraft(item?.content ?? initial);
    setSkills(item?.content.audience.skills.join("، ") ?? "");
    setPreview(undefined);
    setError("");
    setNotice("");
    setConfirm("");
    setDate("");
    setIdea(undefined);
  }
  function change(patch: Partial<Draft>) {
    setError("");
    setDraft({ ...draft, ...patch });
    setPreview(undefined);
    setConfirm("");
    setNotice("");
  }
  function segment(patch: Partial<Audience>) {
    change({ audience: { ...audience, ...patch } });
  }
  const content = draft;
  const dirty = !row || JSON.stringify(content) !== JSON.stringify(row.content);
  const unsaved =
    editing &&
    !locked &&
    dirty &&
    JSON.stringify(content) !== JSON.stringify(initial);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);
  function setTerms(value: string) {
    setSkills(value);
    segment({
      skills: [
        ...new Set(
          value
            .split(/[,،]/)
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      ],
    });
  }
  function insert(key: string, end = "") {
    const name = end ? "body" : field.current,
      node = name === "body" ? body.current : subject.current;
    if (!node) return;
    const left = node.selectionStart ?? 0,
      right = node.selectionEnd ?? 0;
    const result =
      node.value.slice(0, left) +
      key +
      node.value.slice(left, right) +
      end +
      node.value.slice(right);
    if (result.length > node.maxLength) {
      setError("طول متن از حد مجاز بیشتر است.");
      return;
    }
    change({ [name]: result });
    requestAnimationFrame(() => {
      node.focus();
      node.setSelectionRange(left + key.length, right + key.length);
    });
  }
  const issue = templateIssue(draft.subject, draft.body);
  const changed =
    !!preview &&
    !!counts &&
    counts.audience_version !== preview.audience.audience_version;
  async function run(op: string) {
    if (guard.current) return;
    if (
      ["preview", "save"].includes(op) &&
      (!draft.name.trim() || !audience.pools.length || issue)
    ) {
      setError(
        !draft.name.trim()
          ? "نام کمپین را بنویسید."
          : !audience.pools.length
            ? "حداقل یک استخر انتخاب کنید."
            : issue,
      );
      return;
    }
    if (op === "schedule" && new Date(date).getTime() <= Date.now()) {
      setError("زمان ارسال باید در آینده باشد.");
      setConfirm("");
      return;
    }
    guard.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (op === "reload") {
        open(await apiRequest<RecordRow>(base + row!.id + "/"));
      } else if (op === "ai") {
        setIdea(await post(base + "generate/", { goal, tone }));
        setNotice(
          "پیشنهاد آماده است. قبل از استفاده، درستی متن را بررسی کنید.",
        );
      } else if (op === "preview") {
        setReady(false);
        setPreview(undefined);
        setPreview(await post(base + "preview/", content));
        if (canCount) void counter.refetch();
      } else {
        const result =
          op === "save"
            ? await post<RecordRow>(
                row ? base + row.id + "/" : base,
                row ? { ...content, revision: row.revision } : content,
                row ? "PUT" : "POST",
              )
            : await post<RecordRow>(base + row!.id + "/" + op + "/", {
                revision: row!.revision,
                ...(op === "approve"
                  ? { audience_version: preview?.audience.audience_version }
                  : {}),
                ...(op === "schedule"
                  ? { scheduled_at: new Date(date).toISOString() }
                  : {}),
              });
        open(result);
        setNotice("تغییرات ثبت شد.");
        if (visible)
          requestAnimationFrame(() =>
            document
              .querySelector<HTMLElement>(".cm-head")
              ?.scrollIntoView({ block: "start" }),
          );
        void list.refetch();
      }
    } catch (e) {
      setConfirm("");
      if (op === "approve") {
        setPreview(undefined);
        if (canCount) void counter.refetch();
      }
      if ((e as { status: number })?.status === 409 && row) stale(true);
      setError(
        e instanceof Error && /[آ-ی]/.test(e.message)
          ? e.message
          : "اطلاعات و زمان واردشده را بررسی کنید و دوباره تلاش کنید.",
      );
    } finally {
      guard.current = false;
      setBusy(false);
    }
  }

  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  const controls = row && (
    <div className="cm-ops">
      {" "}
      {row.state === "approved" && (
        <label className="block">
          زمان ارسال به وقت دستگاه
          <input
            dir="ltr"
            type="datetime-local"
            className={input}
            value={date}
            onChange={(e) => setDate(e.target.value)}
          />
        </label>
      )}
      <div className="flex flex-wrap gap-2">
        {[
          ...(row.state === "draft" &&
          preview?.audience.total &&
          !dirty &&
          !changed &&
          counts
            ? ["approve"]
            : []),
          ...(row.state === "approved" && date ? ["schedule"] : []),
          ...(["scheduled", "running"].includes(row.state) ? ["pause"] : []),
          ...(row.state === "paused" ? ["resume"] : []),
          ...(!["cancelled", "completed"].includes(row.state)
            ? ["cancel"]
            : []),
        ].map((op) => (
          <button
            key={op}
            disabled={busy}
            className={op === "cancel" ? btn : primary}
            onClick={() => setConfirm(op)}
          >
            {transitions[op]}
          </button>
        ))}
      </div>
    </div>
  );
  return (
    <section className="cm" dir="rtl">
      <header className="cm-head">
        <div>
          <h2>
            {editing
              ? locked
                ? row?.content.name
                : row
                  ? "ویرایش کمپین"
                  : "ساخت کمپین"
              : "کمپین‌های جذب"}
          </h2>
          <p>
            {editing
              ? row
                ? labels[row.state] +
                  " · نسخهٔ " +
                  num(row.version) +
                  (unsaved ? " · تغییرات ذخیره نشده" : "")
                : "پیش‌نویس جدید"
              : "مدیریت پیام‌ها و پیگیری تعامل با استعدادها"}
          </p>
        </div>
        {!editing ? (
          <Button primary onClick={() => open()}>
            <Plus size={18} />
            کمپین جدید
          </Button>
        ) : (
          <div className="cm-tools">
            <Button
              disabled={busy}
              onClick={() => {
                if (
                  unsaved &&
                  !window.confirm(
                    "تغییرات ذخیره نشده است. از ویرایش خارج می‌شوید؟",
                  )
                )
                  return;
                setEditing(false);
                void list.refetch();
              }}
            >
              <ArrowRight size={17} />
              فهرست کمپین‌ها
            </Button>
            {!locked && (
              <Button
                primary
                disabled={busy || !dirty}
                onClick={() => void run("save")}
              >
                <Save size={16} />
                ذخیرهٔ پیش‌نویس
              </Button>
            )}
          </div>
        )}
      </header>
      {!editing ? (
        <div className={box}>
          <div className="cm-tools cm-filters">
            <label>
              <Search size={18} />
              <input
                aria-label="جست‌وجوی کمپین"
                maxLength={160}
                placeholder="جست‌وجوی نام یا موضوع"
                value={term}
                onChange={(e) => search(e.target.value)}
              />
            </label>
            <select
              aria-label="وضعیت کمپین"
              className={input}
              value={filter}
              onChange={(e) => filterBy(e.target.value)}
            >
              <option value="">همهٔ وضعیت‌ها</option>
              {[
                "draft",
                "approved",
                "scheduled",
                "running",
                "paused",
                "completed",
                "cancelled",
              ].map((k) => (
                <option key={k} value={k}>
                  {labels[k]}
                </option>
              ))}
            </select>
            <Button
              aria-label="به‌روزرسانی فهرست"
              disabled={list.isFetching}
              onClick={() => void list.refetch()}
            >
              <RefreshCw size={17} />
            </Button>
          </div>
          {list.isPending ? (
            <p role="status">دریافت کمپین‌ها…</p>
          ) : list.isError ? (
            <Button onClick={() => void list.refetch()}>
              دریافت دوبارهٔ فهرست
            </Button>
          ) : !rows.length ? (
            <EmptyState
              icon={Mail}
              title={
                query || filter
                  ? "کمپینی پیدا نشد"
                  : "هنوز کمپینی ثبت نشده است."
              }
            >
              {filter || query ? (
                <Button
                  onClick={() => {
                    search("");
                    filterBy("");
                  }}
                >
                  پاک کردن فیلترها
                </Button>
              ) : (
                <p>از «کمپین جدید» شروع کنید و مخاطبان مجاز را انتخاب کنید.</p>
              )}
            </EmptyState>
          ) : (
            <>
              <div className="cm-row cm-columns" aria-hidden="true">
                <span>نام و موضوع</span>
                <span>وضعیت</span>
                <span>زمان برنامه‌ریزی‌شده</span>
                <span>عملیات</span>
              </div>
              {rows.map((item) => (
                <button
                  key={item.id}
                  className="cm-row"
                  onClick={() => open(item)}
                >
                  <span>
                    <strong>{item.content.name}</strong>
                    <small>{item.content.subject}</small>
                  </span>
                  <span>
                    <strong data-state={item.state}>{labels[item.state]}</strong>
                    <small>نسخهٔ {num(item.version)}</small>
                  </span>
                  <span>
                    {item.scheduled_at
                      ? new Date(item.scheduled_at).toLocaleString("fa-IR")
                      : "بدون زمان‌بندی"}
                  </span>
                  <span>
                    {item.state === "draft" ? (
                      <>
                        <PencilLine size={16} /> ویرایش
                      </>
                    ) : (
                      <>
                        <ChartNoAxesCombined size={17} /> گزارش
                      </>
                    )}
                  </span>
                </button>
              ))}
            </>
          )}
          {list.hasNextPage && (
            <Button
              disabled={list.isFetching}
              onClick={() => void list.fetchNextPage()}
            >
              کمپین‌های بیشتر
            </Button>
          )}
        </div>
      ) : (
        <>
          {error && (
            <div ref={alertRef} tabIndex={-1} role="alert" className="cm-error">
              {error}
              {conflict && (
                <Button
                  onClick={() => {
                    if (
                      !unsaved ||
                      window.confirm(
                        "با دریافت نسخهٔ سرور، تغییرات محلی کنار گذاشته می‌شود. ادامه می‌دهید؟",
                      )
                    )
                      void run("reload");
                  }}
                >
                  دریافت نسخهٔ سرور
                </Button>
              )}
            </div>
          )}
          {(notice || busy) && (
            <p role="status" className="cm-feedback">
              {busy ? "در حال پردازش…" : notice}
            </p>
          )}
          {locked && row ? (
            <>
              <div className="cm-block cm-managed">
                <div className="cm-tools">
                  <h3>
                    <CalendarClock size={18} />
                    {row.content.subject}
                  </h3>
                  {row.scheduled_at && (
                    <p>
                      زمان برنامه‌ریزی‌شده{" "}
                      {new Date(row.scheduled_at).toLocaleString("fa-IR")}
                    </p>
                  )}
                  <Button
                    onClick={() => toggleMessage(!showMessage)}
                    aria-expanded={showMessage}
                  >
                    <Mail size={16} />
                    متن تأییدشده
                  </Button>
                  {showMessage && (
                    <p className="whitespace-pre-wrap">{row.content.body}</p>
                  )}
                </div>
                {!["completed", "cancelled"].includes(row.state) && (
                  <fieldset disabled={busy}>{controls}</fieldset>
                )}
              </div>
              <Report key={row.id} scope={scope} row={row} visible={visible} />
            </>
          ) : (
            <div className="cm-grid">
              <nav className="cm-jump" aria-label="بخش‌های کمپین">
                {[recipientRef, messageRef, previewRef].map((r, i) => (
                  <Button
                    key={i}
                    onClick={() => {
                      r.current?.focus();
                      r.current?.scrollIntoView({ block: "start" });
                    }}
                  >
                    {["مخاطبان", "متن ایمیل", "بازبینی"][i]}
                  </Button>
                ))}
              </nav>
              <fieldset
                tabIndex={-1}
                ref={recipientRef}
                className="cm-block cm-segment"
                disabled={busy}
              >
                <h3>
                  <UsersRound size={18} />
                  انتخاب مخاطبان
                </h3>
                <div className="cm-count" aria-live="polite">
                 <small>{num(audience.pools.length)} استخر · {num(audience.tags?.length??0)} برچسب · {num(audience.skills.length)} مهارت · {audience.sources.length?num(audience.sources.length)+" منبع":"همهٔ منابع"}</small>
                  {!audience.pools.length ? (
                    "برای شمارش، استخر انتخاب کنید."
                  ) : counter.isError && canCount ? (
                    <Button onClick={() => void counter.refetch()}>
                      شمارش دوبارهٔ مخاطبان
                    </Button>
                  ) : counts ? (
                    <>
                      <strong>{num(counts.total)} مخاطب مجاز</strong>
                      <p>
                        {num(counts.registered)} ثبت‌نامی ·{" "}
                        {num(counts.sourced)} جذب مستقیم
                      </p>
                    </>
                  ) : (
                    "بررسی رضایت و حذف تکراری‌ها…"
                  )}
                </div>{" "}
                <label className="block">
                  نام کمپین
                  <input
                    className={input}
                    maxLength={160}
                    value={draft.name}
                    onChange={(e) => change({ name: e.target.value })}
                  />
                </label>
                <h4>استخرهای استعداد</h4>
                {groups.isError ? (
                  <button className={btn} onClick={() => void groups.refetch()}>
                    دریافت دوبارهٔ استخرها
                  </button>
                ) : groups.data?.length === 0 ? (
                  <p>در بخش جذب استعداد یک استخر فعال بسازید.</p>
                ) : null}
                <div className="max-h-48 space-y-2 overflow-auto">
                  {groups.data?.map((p) => (
                    <label
                      key={p.id}
                      className="flex items-center gap-2 break-words"
                    >
                      <input
                        type="checkbox"
                        checked={audience.pools.includes(p.id)}
                        onChange={() =>
                          segment({ pools: toggle(audience.pools, p.id) })
                        }
                      />
                      {p.name}
                    </label>
                  ))}
                </div>
                <h4>برچسب‌های کارجو</h4>
                {tags.isError ? (
                  <Button onClick={() => void tags.refetch()}>
                    دریافت دوبارهٔ برچسب‌ها
                  </Button>
                ) : tags.data?.length ? (
                  <div className="cm-chips">
                    {tags.data.map((tag) => (
                      <label key={tag.id}>
                        <input
                          type="checkbox"
                          checked={audience.tags?.includes(tag.id) ?? false}
                          onChange={() =>
                            segment({
                              tags: toggle(audience.tags ?? [], tag.id),
                            })
                          }
                        />
                        {tag.name}
                      </label>
                    ))}
                  </div>
                ) : (
                  <p>
                    {tags.isPending
                      ? "دریافت برچسب‌ها…"
                      : "برچسبی ثبت نشده است."}
                  </p>
                )}
                {!!audience.tags?.length && (
                  <p>
                    داشتن حداقل یک برچسب کافی است. پرونده‌های بیرونی فاقد برچسب
                    کنار گذاشته می‌شوند.{" "}
                    <button
                      className="cm-link"
                      onClick={() => segment({ tags: [] })}
                    >
                      پاک کردن برچسب‌ها
                    </button>
                  </p>
                )}
                <label className="block">
                  مهارت‌های الزامی، جداشده با ویرگول
                  <input
                    className={input}
                    value={skills}
                    onChange={(e) => {
                      setTerms(e.target.value);
                    }}
                  />
                </label>
                <label className="block">
                  حداقل سابقه به سال
                  <input
                    className={input}
                    type="number"
                    min="0"
                    max="100"
                    step="0.5"
                    value={audience.min_years}
                    onChange={(e) =>
                      segment({ min_years: Number(e.target.value) })
                    }
                  />
                </label>
                <label className="block">
                  فرصت شغلی
                  <select
                    className={input}
                    value={audience.job_id ?? ""}
                    onChange={(e) =>
                      segment({ job_id: e.target.value || null })
                    }
                  >
                    <option value="">عمومی</option>
                    {jobs.map((j) => (
                      <option key={j.job_id} value={j.job_id}>
                        {j.title}
                      </option>
                    ))}
                  </select>
                </label>
                <p className="text-sm text-muted">
                  برای آگهی انتخابی، درخواست‌های قبلی همان آگهی کنار گذاشته
                  می‌شوند.
                </p>
                {jobs.find((j) => j.job_id === audience.job_id)?.skills_required
                  ?.length ? (
                  <button
                    className={btn}
                    onClick={() => {
                      const required =
                        jobs.find((j) => j.job_id === audience.job_id)
                          ?.skills_required ?? [];
                      setTerms(
                        [
                          ...new Set([...content.audience.skills, ...required]),
                        ].join("، "),
                      );
                    }}
                  >
                    افزودن مهارت‌های آگهی
                  </button>
                ) : null}
                <p>منبع عضویت · خالی یعنی همه</p>
                {sources.isError && (
                  <button
                    className={btn}
                    onClick={() => void sources.refetch()}
                  >
                    دریافت دوبارهٔ منابع
                  </button>
                )}
                <div className="cm-chips">
                  {[
                    ...new Set([...(sources.data ?? []), ...audience.sources]),
                  ].map((s) => (
                    <label key={s}>
                      <input
                        type="checkbox"
                        checked={audience.sources.includes(s)}
                        onChange={() =>
                          segment({ sources: toggle(audience.sources, s) })
                        }
                      />{" "}
                      <bdi>{sourceName(s)}</bdi>
                    </label>
                  ))}
                </div>
              </fieldset>
              <div className="cm-work">
                <fieldset
                  tabIndex={-1}
                  ref={messageRef}
                  className="cm-block cm-editor"
                  disabled={busy}
                >
                  <h3>
                    <PencilLine size={18} />
                    محتوای ایمیل
                  </h3>
                  <div className="cm-ai">
                    {" "}
                    <label className="block">
                      هدف
                      <select
                        className={input}
                        value={goal}
                        onChange={(e) => {
                          setIdea(undefined);
                          setGoal(e.target.value);
                        }}
                      >
                        <option value="opportunities">معرفی فرصت شغلی</option>
                        <option value="news">خبرنامه</option>
                        <option value="community">حفظ ارتباط</option>
                      </select>
                    </label>
                    <label className="block">
                      لحن
                      <select
                        className={input}
                        value={tone}
                        onChange={(e) => {
                          setIdea(undefined);
                          setTone(e.target.value);
                        }}
                      >
                        <option value="formal">رسمی</option>
                        <option value="friendly">صمیمی</option>
                      </select>
                    </label>
                    <p className="text-sm leading-7 text-muted">
                      فقط هدف و لحن به هوش مصنوعی ارسال می‌شوند. نام‌ها هنگام
                      آماده‌سازی ایمیل در سامانه جای‌گذاری می‌شوند.
                    </p>
                    <button
                      className={btn}
                      aria-busy={busy}
                      onClick={() => void run("ai")}
                    >
                      <Sparkles size={16} />
                      پیشنهاد متن با هوش مصنوعی
                    </button>
                    {busy && <p role="status">در حال پردازش…</p>}
                    {idea && (
                      <div className="space-y-3 rounded-xl bg-wash p-4 leading-7">
                        <strong>{idea.subject}</strong>
                        <p>{idea.body}</p>
                        <button
                          className={btn}
                          onClick={() =>
                            change({ subject: idea.subject, body: idea.body })
                          }
                        >
                          جایگزینی متن و موضوع
                        </button>
                      </div>
                    )}
                  </div>
                  <label>
                    موضوع
                    <input
                      ref={subject}
                      maxLength={180}
                      className={input}
                      value={draft.subject}
                      onFocus={() => (field.current = "subject")}
                      onChange={(e) => change({ subject: e.target.value })}
                    />
                  </label>
                  <div
                    className="cm-tools"
                    role="group"
                    aria-label="درج متغیر در محل نشانگر"
                  >
                    <span>درج متغیر</span>
                    {[
                      ["name", "نام مخاطب"],
                      ["organization", "سازمان"],
                      ["job", "عنوان آگهی"],
                    ].map(([key, title]) => (
                      <Button
                        key={key}
                        onClick={() => insert("{{" + key + "}}")}
                      >
                        <Plus size={14} />
                        {title}
                      </Button>
                    ))}
                  </div>
                  <div className="cm-edit-surface"><label>
                    متن پیام
                    <textarea
                      ref={body}
                      rows={7}
                      maxLength={20000}
                      className={input}
                      value={draft.body}
                      onFocus={() => (field.current = "body")}
                      onChange={(e) => change({ body: e.target.value })}
                    />
                  </label>
                  <div className="cm-tools">
                    <Button onClick={() => insert("<strong>", "</strong>")}>
                      پررنگ
                    </Button>
                    <Button onClick={() => insert("<em>", "</em>")}>
                      تأکید
                    </Button>
                    <Button onClick={() => insert("<h2>", "</h2>")}>
                      تیتر
                    </Button>
                    <label>
                      رنگ قالب{" "}
                      <select
                        className={input}
                        value={draft.theme}
                        onChange={(e) => change({ theme: e.target.value })}
                      >
                        <option value="teal">سبزآبی</option>
                        <option value="indigo">نیلی</option>
                      </select>
                    </label>
                  </div>
                  </div><p>
                    برچسب‌های مجاز بدون ویژگی{" "}
                    <bdi>p, br, strong, em, ul, ol, li, h2</bdi>
                  </p>
                  {!!issue && draft.body && draft.subject && (
                    <div role="status" className="cm-error">
                      {issue}
                    </div>
                  )}
                </fieldset>
                <fieldset
                  tabIndex={-1}
                  ref={previewRef}
                  className="cm-block"
                  disabled={busy}
                >
                  <div className="cm-head">
                    <h3>
                      <Eye size={18} />
                      بازبینی و تأیید
                    </h3>
                    <Button onClick={() => void run("preview")}>
                      پیش‌نمایش ایمیل
                    </Button>
                  </div>
                  {!preview ? (
                    <p>
                      پس از ذخیره و بازبینی پیش‌نمایش، می‌توانید فهرست مخاطبان و
                      متن را تأیید کنید.
                    </p>
                  ) : (
                    <>
                      <div className="cm-tools">
                        <strong>
                          مخاطبان مجاز فعلی · {num(preview.audience.total)} نفر
                        </strong>
                        <Button
                          aria-pressed={!mobile}
                          onClick={() => resize(false)}
                        >
                          <Monitor size={16} />
                          رایانه
                        </Button>
                        <Button
                          aria-pressed={mobile}
                          onClick={() => resize(true)}
                        >
                          <Smartphone size={16} />
                          موبایل
                        </Button>
                      </div>
                      <span role="status" className="sr-only">{ready?"پیش‌نمایش بارگذاری شد":"در حال بارگذاری پیش‌نمایش"}</span>
                      <div className="cm-preview" data-mobile={mobile}>
                        <strong>{preview.subject}</strong>
                        <iframe
                          title="نمونهٔ ایمیل"
                          sandbox=""
                          onLoad={()=>setReady(true)}
                          srcDoc={'<!doctype html><html dir="rtl" lang="fa"><head><meta charset="utf-8"><link rel="stylesheet" crossorigin="anonymous" href="/mail-preview.css"></head><body class="'+(draft.theme==="indigo"?"indigo":"teal")+'">'+preview.html.replace(/ style="[^"]*"/g,"")+'</body></html>'}
                        />
                      </div>
                      <p>
                        در ارسال، پیوند ورود یا دعوت و لغو اشتراک افزوده می‌شود.
                        ثبت تعامل مجوز جداگانه می‌خواهد.
                      </p>
                      {changed && (
                        <p role="alert">
                          فهرست مخاطبان عوض شده است. پیش‌نمایش را تازه کنید.
                        </p>
                      )}
                      {dirty && (
                        <p>
                          پیش از تأیید، تغییرات را ذخیره کنید و پیش‌نمایش تازه
                          بگیرید.
                        </p>
                      )}
                    </>
                  )}
                  {controls}
                </fieldset>
                {row && (
                  <details className={box}>
                    <summary>تاریخچهٔ نسخه‌های پیش‌نویس</summary>
                    <Versions id={row.id} scope={scope} version={row.version} />
                  </details>
                )}
              </div>
            </div>
          )}
          {confirm && visible && (
            <Dialog
              title={transitions[confirm]}
              onClose={() => setConfirm("")}
              busy={busy}
            >
              <p>
                {draft.name} · {draft.subject}
              </p>
              <p>
                {confirm === "approve"
                  ? "پس از تأیید، متن و فهرست " +
                    num(preview!.audience.total) +
                    " مخاطب قفل می‌شود."
                  : confirm === "schedule"
                    ? "ارسال در " +
                      new Date(date).toLocaleString("fa-IR") +
                      " برنامه‌ریزی شود؟"
                    : transitions[confirm] + " انجام شود؟"}
              </p>
              <div className="cm-tools">
                <Button
                  data-start
                  disabled={busy}
                  onClick={() => setConfirm("")}
                >
                  انصراف
                </Button>
                <Button
                  primary
                  disabled={
                    busy || (confirm === "approve" && (changed || !counts))
                  }
                  onClick={() => void run(confirm)}
                >
                  <Send size={16} />
                  تأیید نهایی
                </Button>
              </div>
            </Dialog>
          )}
        </>
      )}
    </section>
  );
}
function Versions({
  id,
  scope,
  version,
}: {
  id: string;
  scope: string;
  version: number;
}) {
  const versions = useQuery({
    queryKey: ["campaign-versions", scope, id, version],
    queryFn: () =>
      apiRequest<{ version: number; content: Draft }[]>(
        base + id + "/versions/",
      ),
  });
  return versions.isError ? (
    <Button onClick={() => void versions.refetch()}>
      دریافت دوبارهٔ نسخه‌ها
    </Button>
  ) : (
    <>
      {versions.data?.map((v) => (
        <p key={v.version}>
          نسخهٔ {num(v.version)} · {v.content.subject}
          <br />
          {v.content.body}
        </p>
      ))}
    </>
  );
}
