import { useState, useRef, useEffect, useId, lazy, Suspense } from "react";
import {
  useQuery,
  useMutation,
  useInfiniteQuery,
  useQueryClient,
  type InfiniteData,
} from "@tanstack/react-query";
import {
  ArrowUpLeft,
  AtSign,
  BriefcaseBusiness,
  CalendarDays,
  Check,
  Clock3,
  ContactRound,
  FolderOpen,
  GraduationCap,
  History,
  LockKeyhole,
  Mail,
  MessageSquare,
  NotebookPen,
  Pencil,
  Phone,
  Plus,
  RefreshCw,
  ShieldCheck,
  Tags,
  Trash2,
  UsersRound,
  X,
} from "lucide-react";
import { Button, Dialog, Loading, Problem, EmptyState } from "./WorkspaceUI";
import { apiRequest, ApiError } from "../services/apiClient";
import {
  root,
  collect,
  type Member,
  type Pool,
  type Filters,
} from "../services/poolApi";
import {
  STATUS_COLUMNS,
  type ApplicationListItem,
  type ApplicationStatus,
} from "../types/application";
import "./candidateDrawer.css";

const Dossier = lazy(() => import("./CandidateDossier"));
type Tag = { id: string; name: string };
type Note = {
  id: string;
  content: string;
  is_private: boolean;
  mentions: string[];
  author_id: string;
  created_at: string;
  updated_at: string;
};
type Colleague = { id: string; email: string };
type App = {
  application_id: string;
  title: string;
  created_at: string;
  current_status: ApplicationStatus;
  updated_at: string;
  score_ai: number | null;
};
type Profile = {
  visible: boolean;
  external: boolean;
  source: string;
  added_at: string;
  expires_at: string | null;
  granted_at?: string;
  kind?: string;
  preview?: { fields: string[]; counts: Record<string, number> };
  name?: string;
  phone?: string;
  email?: string;
  candidate_id?: string;
  application_id?: string;
  consent_state: string;
  tags?: Array<Tag & { link_id: string }>;
  skills?: string[];
  work?: Array<{ company?: string; job_title?: string; duration?: string }>;
  education?: Array<{ degree?: string; university?: string }>;
  applications?: App[];
  history?: Array<{
    application_id: string;
    changed_at: string;
    old_status?: string;
    new_status: string;
  }>;
};
type Draft = {
  content: string;
  is_private: boolean;
  mentions: string[];
  original?: Note;
};
const fresh = (): Draft => ({ content: "", is_private: true, mentions: [] });
const human = (value: string) =>
  STATUS_COLUMNS.find((x) => x.value === value)?.label ?? "ثبت وضعیت";
const date = (v: string) =>
  new Date(v).toLocaleDateString("fa-IR", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
const sourceNames: Record<string, string> = {
  manual: "دستی",
  linkedin: "لینکدین",
  referral: "معرفی",
  direct: "مستقیم",
  silver_medalist: "پیشنهاد استخدام",
};
const number = (n: number) => n.toLocaleString("fa-IR");
const fail = (e: unknown) =>
  e instanceof ApiError
    ? ((
        {
          403: "دسترسی ندارید یا اعتبار رضایت پایان یافته است.",
          404: "عضویت یا رکورد دیگر در دسترس نیست.",
          409: "اطلاعات تغییر کرده یا تکراری است. نسخهٔ تازه را بررسی کنید.",
          422: "مقادیر واردشده یا همکاران انتخاب‌شده معتبر نیستند.",
        } as Record<number, string>
      )[e.status] ?? "پاسخ سرور معتبر نبود.")
    : "اتصال برقرار نشد. پیش از تلاش دوباره وضعیت را بررسی کنید.";
type Props = {
  scope: string;
  pool: Pick<Pool, "id" | "name">;
  member: Pick<Member, "id">;
  close: () => void;
  remove?: () => void;
  move?: () => void;
};

export default function CandidateDrawer({
  scope,
  pool,
  member,
  close,
  remove,
  move,
}: Props) {
  const cache = useQueryClient();
  const url = root + pool.id + "/crm/" + member.id + "/";
  const key = ["pool-crm", scope, pool.id, member.id];
  const self = scope.split("/")[1];
  const [tab, setTab] = useState("overview"),
    [draft, setDraft] = useState<Draft>(fresh),
    [tag, setTag] = useState(""),
    [editTags, setEditTags] = useState(false);
  const [discard, setDiscard] = useState(false),
    [deleting, setDeleting] = useState<Note>(),
    [dossier, setDossier] = useState<ApplicationListItem>(),
    [notice, setNotice] = useState("");
  const [expired, setExpired] = useState(false);
  const shared = { retry: false, gcTime: 0, staleTime: 0 } as const;
  const profile = useQuery({
    ...shared,
    queryKey: key,
    queryFn: ({ signal }) => apiRequest<Profile>(url, { signal }),
    refetchInterval: 30000,
  });
  const p = profile.data;
  const allowed = !!p?.visible && !profile.isError && !expired;
  const notes = useInfiniteQuery({
    ...shared,
    queryKey: [...key, "notes"],
    enabled: allowed && tab === "notes",
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      apiRequest<{ items: Note[]; next_cursor: string | null }>(
        url +
          "notes/?limit=20" +
          (pageParam ? "&cursor=" + encodeURIComponent(pageParam) : ""),
        { signal },
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 30000,
  });
  const people = useQuery({
    ...shared,
    queryKey: [...key, "people"],
    enabled: allowed && tab === "notes",
    queryFn: ({ signal }) =>
      apiRequest<Colleague[]>(url + "colleagues/", { signal }),
  });
  const available = useQuery({
    queryKey: ["tags", scope],
    enabled: allowed && editTags,
    queryFn: ({ signal }) => collect<Tag>("/candidate-tags/", signal),
    retry: false,
  });
  const dirty = !!(
    draft.content.trim() ||
    draft.original ||
    draft.mentions.length ||
    tag.trim()
  );
  const closeGuard = () => {
    if (dirty) setDiscard(true);
    else close();
  };
  const area = useRef<HTMLDivElement>(null);
  useEffect(() => {
    area.current?.scrollTo?.(0, 0);
  }, [tab]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  useEffect(() => {
    if (!p?.expires_at) return;
    const until = Date.parse(p.expires_at);
    let timer: number;
    function check() {
      const left = until - Date.now();
      if (left <= 0) {
        setExpired(true);
        return;
      }
      timer = window.setTimeout(check, Math.min(left, 3600000));
    }
    check();
    return () => window.clearTimeout(timer);
  }, [p?.expires_at]);
  const mutation = useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: (data: { action: string; [k: string]: unknown }) =>
      apiRequest(url, { method: "POST", body: JSON.stringify(data) }),
    onMutate: () => setNotice(""),
    onSuccess: async (_, data) => {
      if (["note", "edit", "delete"].includes(data.action)) {
        if (data.action !== "delete") setDraft(fresh());
        setDeleting(undefined);
        await cache.invalidateQueries({ queryKey: [...key, "notes"] });
        setNotice(
          data.action === "delete" ? "یادداشت حذف شد." : "یادداشت ذخیره شد.",
        );
      } else {
        setTag("");
        setEditTags(false);
        if (data.action === "create")
          void cache.invalidateQueries({ queryKey: ["tags", scope] });
        const updated = await profile.refetch();
        const current = updated.data;
        if (!updated.isError && current?.visible) {
          const tags = current.tags?.map((t) => t.name) ?? [];
          const directory = ["directory", scope];
          cache.setQueriesData<
            InfiniteData<{ items: Member[]; next_cursor: string | null }>
          >(
            { queryKey: directory, predicate: (q) => q.queryKey[3] === false },
            (old) =>
              old && {
                ...old,
                pages: old.pages.map((page) => ({
                  ...page,
                  items: page.items.map((row) =>
                    row.candidate_id === current.candidate_id &&
                    ["granted", "expiring"].includes(row.consent_state)
                      ? { ...row, tags }
                      : row,
                  ),
                })),
              },
          );
          void cache.invalidateQueries({
            queryKey: directory,
            predicate: (q) => !!(q.queryKey[4] as Filters | undefined)?.tag,
          });
        }
        setNotice(
          data.action === "detach" ? "برچسب جدا شد." : "برچسب اضافه شد.",
        );
      }
    },
    onError: async () => {
      setDeleting(undefined);
      await cache.invalidateQueries({ queryKey: key });
      if (editTags) void available.refetch();
    },
  });
  const busy = mutation.isPending;
  const guard = useRef(closeGuard);
  useEffect(() => {
    guard.current = () => {
      if (!busy) closeGuard();
    };
  });
  useEffect(() => {
    const url = window.location.href;
    const marker = Date.now();
    const mark = () =>
      window.history.pushState(
        { ...window.history.state, crmDrawer: marker },
        "",
        url,
      );
    const back = () => {
      if (window.location.href !== url || history.state?.crmDrawer === marker)
        return;
      mark();
      guard.current();
    };
    const timer = window.setTimeout(() => {
      mark();
      window.addEventListener("popstate", back);
    }, 0);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("popstate", back);
      if (history.state?.crmDrawer === marker) history.back();
    };
  }, []);
  const assigned = p?.tags ?? [];
  const options =
    available.data?.filter(
      (t) =>
        !assigned.some((a) => a.id === t.id) &&
        t.name.toLowerCase().includes(tag.trim().toLowerCase()),
    ) ?? [];
  const apps = p?.applications ?? [];
  const chosen = apps.find((a) => a.application_id === p?.application_id);
  const open = (a: App) => {
    if (allowed && p?.candidate_id)
      setDossier({
        ...a,
        candidate_id: p.candidate_id,
        candidate_name: p.name || "کارجو",
      });
  };
  const tabs = [
    ["overview", "نمای کلی", ContactRound],
    ["timeline", "سوابق", History],
    ["notes", "یادداشت‌ها", NotebookPen],
  ] as const;
  return (
    <Dialog
      title="پرونده کارجو"
      className="crm-drawer"
      onClose={closeGuard}
      busy={busy}
    >
      <div className="crm-content" ref={area}>
        {expired ? (
          <Problem>مهلت دسترسی به این پرونده تمام شده است.</Problem>
        ) : profile.isPending ? (
          <Loading />
        ) : profile.isError || !p ? (
          <Problem retry={() => void profile.refetch()}>
            {fail(profile.error)}
          </Problem>
        ) : (
          <>
            <header className="crm-identity">
              <span aria-hidden>{p.name?.[0] || <ContactRound />}</span>
              <div>
                <h3>
                  {p.name ||
                    (p.external ? "پروفایل جذب‌شده" : "کارجوی در انتظار رضایت")}
                </h3>
                <p>{chosen?.title || pool.name}</p>
              </div>
              <Button
                aria-label="تازه‌سازی پرونده"
                title="تازه‌سازی پرونده"
                disabled={profile.isFetching}
                onClick={() => void cache.invalidateQueries({ queryKey: key })}
              >
                <RefreshCw size={17} aria-hidden />
              </Button>
            </header>
            <div className="crm-meta">
              <span className={allowed ? "verified" : "waiting"}>
                <ShieldCheck size={15} aria-hidden />
                {allowed
                  ? p.consent_state === "expiring"
                    ? "نزدیک انقضا"
                    : "رضایت معتبر"
                  : "دسترسی محدود"}
              </span>
              <span>{sourceNames[p.source] ?? "سایر منابع"}</span>
              <span>{pool.name}</span>
            </div>
            {allowed && (
              <nav aria-label="بخش‌های پرونده">
                {tabs.map(([id, text, Icon]) => (
                  <button
                    key={id}
                    aria-pressed={tab === id}
                    onClick={() => {
                      setTab(id);
                      setNotice("");
                    }}
                  >
                    <Icon size={17} aria-hidden />
                    {text}
                  </button>
                ))}
              </nav>
            )}
            {notice && (
              <p className="crm-success" role="status">
                <Check size={17} />
                {notice}
              </p>
            )}
            {mutation.isError && <Problem>{fail(mutation.error)}</Problem>}
            {busy && <p role="status">در حال ذخیره…</p>}
            {(!allowed || tab === "overview") && (
              <>
                {allowed && (
                  <>
                    <section>
                      <h4>
                        <Mail />
                        اطلاعات تماس
                      </h4>
                      <div className="crm-contacts">
                        {p.email && (
                          <a
                            href={
                              "mailto:" +
                              encodeURIComponent(p.email).replace("%40", "@")
                            }
                          >
                            <Mail size={16} />
                            <bdi>{p.email}</bdi>
                          </a>
                        )}
                        {p.phone ? (
                          <a href={"tel:" + p.phone.replace(/[^\d+]/g, "")}>
                            <Phone size={16} />
                            <bdi dir="ltr">{p.phone}</bdi>
                          </a>
                        ) : (
                          <p>شماره تماس ثبت نشده است.</p>
                        )}
                      </div>
                    </section>
                    <section>
                      <h4>
                        <Tags />
                        برچسب‌ها
                        <Button
                          disabled={busy}
                          onClick={() => setEditTags(!editTags)}
                          aria-expanded={editTags}
                        >
                          <Plus size={15} />
                          افزودن برچسب
                        </Button>
                      </h4>
                      <div className="crm-chips">
                        {assigned.map((t) => (
                          <span key={t.id}>
                            {t.name}
                            <button
                              disabled={busy}
                              aria-label={"جدا کردن " + t.name}
                              onClick={() =>
                                mutation.mutate({
                                  action: "detach",
                                  link_id: t.link_id,
                                })
                              }
                            >
                              <X size={14} />
                            </button>
                          </span>
                        ))}
                        {!assigned.length && <p>هنوز برچسبی ندارد.</p>}
                      </div>
                      {editTags && (
                        <div className="crm-tags">
                          <label>
                            نام برچسب
                            <input
                              value={tag}
                              maxLength={100}
                              onChange={(e) => setTag(e.target.value)}
                              placeholder="جست‌وجو یا ساخت برچسب"
                              disabled={busy}
                            />
                          </label>
                          {available.isError ? (
                            <Problem retry={() => void available.refetch()}>
                              برچسب‌ها دریافت نشدند.
                            </Problem>
                          ) : available.isPending ? (
                            <Loading />
                          ) : (
                            <div className="crm-options">
                              {options.map((t) => (
                                <button
                                  key={t.id}
                                  disabled={busy}
                                  onClick={() =>
                                    mutation.mutate({
                                      action: "assign",
                                      tag_id: t.id,
                                    })
                                  }
                                >
                                  {t.name}
                                </button>
                              ))}
                              {tag.trim() &&
                                !available.data.some(
                                  (t) =>
                                    t.name.toLowerCase() ===
                                    tag.trim().toLowerCase(),
                                ) && (
                                  <Button
                                    primary
                                    disabled={busy}
                                    onClick={() =>
                                      mutation.mutate({
                                        action: "create",
                                        name: tag.trim(),
                                      })
                                    }
                                  >
                                    ساخت و افزودن «{tag.trim()}»
                                  </Button>
                                )}
                            </div>
                          )}
                        </div>
                      )}
                    </section>
                    <section>
                      <h4>
                        <BriefcaseBusiness />
                        پیشینه حرفه‌ای
                      </h4>
                      {p.work?.length ? (
                        p.work.map((w, i) => (
                          <div className="crm-work" key={i}>
                            <strong>
                              {[w.job_title, w.company]
                                .filter(Boolean)
                                .join(" · ")}
                            </strong>
                            <span>{w.duration}</span>
                          </div>
                        ))
                      ) : (
                        <p>سابقه شغلی در رزومه مرتبط ثبت نشده است.</p>
                      )}
                      {p.education?.map((e, i) => (
                        <p key={i}>
                          <GraduationCap size={16} />{" "}
                          {[e.degree, e.university].filter(Boolean).join(" · ")}
                        </p>
                      ))}
                      <div className="crm-chips">
                        {p.skills?.map((s) => <bdi key={s}>{s}</bdi>)}
                      </div>
                      {chosen && (
                        <Button onClick={() => open(chosen)}>
                          <FolderOpen size={16} />
                          پرونده درخواست استخدام
                          <ArrowUpLeft size={15} />
                        </Button>
                      )}
                    </section>
                  </>
                )}
                <section>
                  <h4>
                    <ShieldCheck />
                    رضایت و نگهداری
                  </h4>
                  {!allowed && (
                    <p>
                      تا زمان تأیید رضایت، اطلاعات فردی و یادداشت‌ها در این
                      استخر نمایش داده نمی‌شوند.
                    </p>
                  )}
                  <dl>
                    <dt>عضویت در استخر</dt>
                    <dd>{date(p.added_at)}</dd>
                    {p.granted_at && (
                      <>
                        <dt>ثبت رضایت</dt>
                        <dd>{date(p.granted_at)}</dd>
                      </>
                    )}
                    <dt>
                      {p.external
                        ? "پایان نگهداری ورودی"
                        : "پایان اعتبار رضایت"}
                    </dt>
                    <dd>{p.expires_at ? date(p.expires_at) : "تعیین نشده"}</dd>
                  </dl>
                  {p.external ? (
                    <p>
                      ورود از{" "}
                      {p.kind === "pdf"
                        ? "فایل PDF"
                        : p.kind === "json"
                          ? "داده ساختاریافته"
                          : "حساب متصل"}{" "}
                      · {number(p.preview?.fields.length ?? 0)} فیلد مجاز در
                      خلاصهٔ ورودی. پروندهٔ استخدامی به این شناسه پیوند نخورده
                      است.
                    </p>
                  ) : (
                    <div className="crm-actions">
                      {move && (
                        <Button disabled={busy || dirty} onClick={move}>
                          انتقال به استخر دیگر
                        </Button>
                      )}
                      {remove && (
                        <Button disabled={busy || dirty} onClick={remove}>
                          پایان عضویت
                        </Button>
                      )}
                    </div>
                  )}
                </section>
              </>
            )}
            {allowed && tab === "timeline" && (
              <Timeline apps={apps} history={p.history ?? []} open={open} />
            )}
            {allowed && tab === "notes" && (
              <>
                <section>
                  <h4>
                    <NotebookPen />
                    {draft.original ? "ویرایش یادداشت" : "یادداشت جدید"}
                  </h4>
                  <fieldset disabled={busy}>
                    <label className="crm-private">
                      <input
                        type="checkbox"
                        checked={draft.is_private}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            is_private: e.target.checked,
                            mentions: [],
                          })
                        }
                      />
                      <LockKeyhole size={15} />
                      خصوصی، فقط برای من
                    </label>
                    <Editor
                      draft={draft}
                      setDraft={setDraft}
                      people={people.data ?? []}
                      self={self}
                    />
                    {people.isError && (
                      <Problem retry={() => void people.refetch()}>
                        فهرست همکاران دریافت نشد.
                      </Problem>
                    )}
                    <div className="crm-actions">
                      <Button
                        primary
                        disabled={!draft.content.trim()}
                        onClick={() =>
                          mutation.mutate({
                            action: draft.original ? "edit" : "note",
                            id: draft.original?.id,
                            expected_updated_at: draft.original?.updated_at,
                            content: draft.content,
                            is_private: draft.is_private,
                            mentions: draft.mentions,
                          })
                        }
                      >
                        {draft.original ? "ذخیره تغییرات" : "ثبت یادداشت"}
                      </Button>
                      {draft.original && (
                        <Button
                          onClick={() => {
                            setDraft(fresh());
                            mutation.reset();
                          }}
                        >
                          لغو ویرایش
                        </Button>
                      )}
                    </div>
                  </fieldset>
                </section>
                {notes.isPending ||
                (notes.isFetching && !notes.isFetchingNextPage) ? (
                  <Loading />
                ) : notes.isError ? (
                  <Problem retry={() => void notes.refetch()}>
                    {fail(notes.error)}
                  </Problem>
                ) : (
                  <>
                    {notes.data.pages[0].items.length === 0 && (
                      <EmptyState
                        icon={MessageSquare}
                        title="هنوز یادداشتی برای نمایش نیست."
                      />
                    )}
                    {notes.data.pages
                      .flatMap((page) => page.items)
                      .map((n) => (
                        <article key={n.id}>
                          <header>
                            {n.is_private ? (
                              <LockKeyhole size={15} />
                            ) : (
                              <UsersRound size={15} />
                            )}
                            <strong>
                              {n.author_id === self
                                ? "من"
                                : (people.data?.find(
                                    (u) => u.id === n.author_id,
                                  )?.email ?? "همکار")}
                            </strong>
                            <span>{n.is_private ? "خصوصی" : "مشترک"}</span>
                            <time>{date(n.created_at)}</time>
                          </header>
                          <p dir="auto">{n.content}</p>
                          <div className="crm-chips">
                            {n.mentions.map((id) => (
                              <bdi key={id}>
                                @
                                {people.data?.find((u) => u.id === id)?.email ??
                                  "همکار"}
                              </bdi>
                            ))}
                          </div>
                          {n.author_id === self && (
                            <div className="crm-actions">
                              <Button
                                disabled={
                                  busy ||
                                  !!draft.content.trim() ||
                                  !!draft.original ||
                                  !!draft.mentions.length
                                }
                                onClick={() => {
                                  setDraft({
                                    original: n,
                                    is_private: n.is_private,
                                    content: n.content,
                                    mentions: n.mentions,
                                  });
                                  area.current?.scrollTo(0, 0);
                                  area.current
                                    ?.querySelector("textarea")
                                    ?.focus();
                                }}
                              >
                                <Pencil size={14} />
                                ویرایش
                              </Button>
                              <Button
                                disabled={busy || n.id === draft.original?.id}
                                onClick={() => setDeleting(n)}
                              >
                                <Trash2 size={14} />
                                حذف
                              </Button>
                            </div>
                          )}
                        </article>
                      ))}
                    {notes.hasNextPage && (
                      <Button
                        disabled={notes.isFetching}
                        onClick={() => void notes.fetchNextPage()}
                      >
                        یادداشت‌های قدیمی‌تر
                      </Button>
                    )}
                  </>
                )}
              </>
            )}
          </>
        )}
      </div>
      {discard && (
        <Dialog
          title="تغییرات ذخیره نشده‌اند"
          onClose={() => setDiscard(false)}
        >
          <p>با بستن پرونده، متن ذخیره‌نشده از دست می‌رود.</p>
          <div className="crm-actions">
            <Button data-start onClick={() => setDiscard(false)}>
              ادامه ویرایش
            </Button>
            <Button onClick={close}>بستن بدون ذخیره</Button>
          </div>
        </Dialog>
      )}
      {allowed && deleting && (
        <Dialog
          title="حذف یادداشت"
          busy={busy}
          onClose={() => setDeleting(undefined)}
        >
          <p>این یادداشت برای همیشه حذف می‌شود.</p>
          <div className="crm-actions">
            <Button
              data-start
              disabled={busy}
              onClick={() => setDeleting(undefined)}
            >
              انصراف
            </Button>
            <Button
              disabled={busy}
              onClick={() =>
                mutation.mutate({
                  action: "delete",
                  id: deleting.id,
                  expected_updated_at: deleting.updated_at,
                })
              }
            >
              تأیید حذف
            </Button>
          </div>
        </Dialog>
      )}
      {allowed && dossier && (
        <Suspense fallback={<Loading />}>
          <Dossier
            application={dossier}
            onClose={() => setDossier(undefined)}
          />
        </Suspense>
      )}
    </Dialog>
  );
}

function Timeline({
  apps,
  history,
  open,
}: {
  apps: App[];
  history: NonNullable<Profile["history"]>;
  open: (a: App) => void;
}) {
  const events = [
    ...apps.map((a) => ({
      when: a.created_at,
      id: a.application_id,
      title: "ثبت درخواست",
    })),
    ...history.map((h) => ({
      when: h.changed_at,
      id: h.application_id,
      title:
        (h.old_status ? human(h.old_status) + " ← " : "") + human(h.new_status),
    })),
  ].sort((a, b) => Date.parse(b.when) - Date.parse(a.when));
  return (
    <>
      <section>
        <h4>
          <CalendarDays />
          درخواست‌های استخدام · {number(apps.length)}
        </h4>
        {apps.map((a) => (
          <button
            key={a.application_id}
            className="crm-app"
            onClick={() => open(a)}
          >
            <strong>{a.title}</strong>
            <span>{human(a.current_status)}</span>
            <ArrowUpLeft size={17} />
          </button>
        ))}
      </section>
      <section>
        <h4>
          <History />
          مسیر استخدام
        </h4>
        <ol>
          {events.map((e, i) => (
            <li key={i}>
              <strong>{e.title}</strong>
              <p>{apps.find((a) => a.application_id === e.id)?.title}</p>
              <time dateTime={e.when}>
                <Clock3 size={13} />
                {date(e.when)} ·{" "}
                {new Date(e.when).toLocaleTimeString("fa-IR", {
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </time>
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}

function Editor({
  draft,
  setDraft,
  people,
  self,
}: {
  draft: Draft;
  setDraft: (d: Draft) => void;
  people: Colleague[];
  self: string;
}) {
  const id = useId(),
    field = useRef<HTMLInputElement>(null);
  const [query, search] = useState(""),
    [expanded, expand] = useState(false),
    [index, select] = useState(0);
  const filtered = people
    .filter(
      (u) =>
        u.id !== self &&
        !draft.mentions.includes(u.id) &&
        u.email
          .toLowerCase()
          .includes(query.trim().replace(/^@/, "").toLowerCase()),
    )
    .slice(0, 8);
  const visible = expanded && filtered.length > 0;
  const active = Math.min(index, filtered.length - 1);
  function choose(u: Colleague) {
    setDraft({ ...draft, mentions: [...draft.mentions, u.id] });
    search("");
    select(0);
    expand(false);
    field.current?.focus();
  }
  return (
    <>
      <textarea
        aria-label="متن یادداشت"
        rows={4}
        maxLength={8000}
        placeholder={
          draft.is_private
            ? "یادداشت خصوصی خود را بنویسید…"
            : "برای اشاره به همکار از @ استفاده کنید…"
        }
        value={draft.content}
        onChange={(e) => {
          const value = e.target.value,
            pos = e.target.selectionStart;
          if (
            !draft.is_private &&
            draft.mentions.length < 30 &&
            /(^|\s)@$/.test(value.slice(0, pos)) &&
            value.length === draft.content.length + 1
          ) {
            field.current?.focus();
            expand(true);
            return;
          }
          setDraft({ ...draft, content: value });
        }}
      />
      {!draft.is_private && (
        <>
          <div className="crm-mention">
            <AtSign size={16} />
            <input
              ref={field}
              role="combobox"
              aria-label="اشاره به همکار"
              autoComplete="off"
              disabled={draft.mentions.length >= 30}
              placeholder="جست‌وجوی ایمیل همکار"
              aria-autocomplete="list"
              aria-expanded={visible}
              aria-controls={visible ? id : undefined}
              aria-activedescendant={visible ? id + active : undefined}
              value={query}
              onFocus={() => expand(true)}
              onBlur={() => expand(false)}
              onChange={(e) => {
                search(e.target.value);
                select(0);
                expand(true);
              }}
              onKeyDown={(e) => {
                if (e.key === "Escape" && expanded) {
                  e.preventDefault();
                  e.stopPropagation();
                  expand(false);
                }
                if (
                  filtered.length &&
                  ["ArrowDown", "ArrowUp"].includes(e.key)
                ) {
                  e.preventDefault();
                  const next = expanded
                    ? (active +
                        (e.key === "ArrowDown" ? 1 : -1) +
                        filtered.length) %
                      filtered.length
                    : 0;
                  expand(true);
                  select(next);
                  requestAnimationFrame(() =>
                    document
                      .getElementById(id + next)
                      ?.scrollIntoView?.({ block: "nearest" }),
                  );
                }
                if (visible && e.key === "Enter") {
                  e.preventDefault();
                  choose(filtered[active]);
                }
              }}
            />
            {visible ? (
              <ul role="listbox" aria-label="همکاران مجاز" id={id}>
                {filtered.map((u, i) => (
                  <li
                    role="option"
                    aria-selected={i === active}
                    key={u.id}
                    id={id + i}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => choose(u)}
                  >
                    <bdi>{u.email}</bdi>
                  </li>
                ))}
              </ul>
            ) : (
              expanded && <p role="status">همکار دیگری پیدا نشد.</p>
            )}
          </div>
          <div className="crm-chips">
            {draft.mentions.map((uid) => {
              const name = people.find((u) => u.id === uid)?.email ?? "همکار";
              return (
                <span key={uid}>
                  <bdi>{name}</bdi>
                  <button
                    type="button"
                    aria-label={"حذف اشاره به " + name}
                    onClick={() =>
                      setDraft({
                        ...draft,
                        mentions: draft.mentions.filter((x) => x !== uid),
                      })
                    }
                  >
                    <X size={15} />
                  </button>
                </span>
              );
            })}
          </div>
          <p>این یادداشت برای مدیران استخدام سازمان قابل مشاهده است.</p>
        </>
      )}
    </>
  );
}
