import CandidateDrawer from "../components/CandidateDrawer";
import {
  Fragment,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useVirtualizer, defaultRangeExtractor } from "@tanstack/react-virtual";
import { useNavigate, Link } from "react-router-dom";
import {
  ArrowRight,
  ChevronLeft,
  Folder,
  FolderPlus,
  UserPlus,
  UsersRound,
  Search,
  Pencil,
  Trash2,
  ArrowLeftRight,
  MoreHorizontal,
  Filter,
  X,
  Check,
} from "lucide-react";
import {
  Button,
  Dialog,
  EmptyState,
  Loading,
  Problem,
} from "../components/WorkspaceUI";
import { ApiError, apiRequest } from "../services/apiClient";
import {
  root,
  bulk,
  collect,
  directory,
  savePool,
  type Action,
  type Filters,
  type Member,
  type Pool,
} from "../services/poolApi";
import { useToast } from "../context/ToastContext";
import type { Job } from "../types/job";

const num = new Intl.NumberFormat("fa-IR");
const date = new Intl.DateTimeFormat("fa-IR", {
  day: "numeric",
  month: "short",
  year: "numeric",
});
const sources: Record<string, string> = {
  manual: "دستی",
  linkedin: "لینکدین",
  referral: "معرفی",
  unknown: "نامشخص",
  direct: "مستقیم",
  silver_medalist: "پیشنهاد استخدام",
};
const displaySource = (s: string) =>
  Object.prototype.hasOwnProperty.call(sources, s) ? sources[s] : s;
const initial: Filters = { search: "", consent: "all", sort: "newest" };
const label = (m: Member) =>
  m.name || (m.candidate_id ? "عضو" : "جذب خارجی") + " · " + m.id.slice(0, 6);
const failure = (e: unknown) =>
  e instanceof ApiError
    ? e.status === 403
      ? "مجوز دسترسی به این بخش را ندارید."
      : e.message
    : "دریافت اطلاعات ممکن نشد. اتصال را بررسی کنید.";
type Props = { scope: string; jobs: Job[]; poolId?: string };

function Editor({
  pool,
  close,
  saved,
}: {
  pool?: Pool;
  close: () => void;
  saved: (p: Pool) => void;
}) {
  const save = useMutation({
    mutationFn: (form: FormData) =>
      savePool(
        pool?.id,
        String(form.get("name")).trim(),
        String(form.get("description")),
      ),
    onSuccess: saved,
  });
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!save.isPending) save.mutate(new FormData(e.currentTarget));
  }
  return (
    <Dialog
      title={pool ? "ویرایش استخر" : "ساخت استخر استعداد"}
      onClose={close}
      busy={save.isPending}
    >
      <form onSubmit={submit} className="pool-form">
        <label>
          نام استخر
          <input
            name="name"
            required
            data-start
            maxLength={160}
            pattern=".*\S.*"
            autoComplete="off"
            defaultValue={pool?.name}
            placeholder="مثلاً مهندسی نرم‌افزار…"
          />
        </label>
        <label>
          توضیحات (اختیاری)
          <textarea
            name="description"
            rows={3}
            maxLength={4000}
            defaultValue={pool?.description ?? ""}
          />
        </label>
        {save.error && <Problem>{failure(save.error)}</Problem>}
        <footer>
          <Button type="submit" primary disabled={save.isPending}>
            {save.isPending
              ? "در حال ذخیره…"
              : pool
                ? "ذخیره تغییرات"
                : "ساخت استخر"}
          </Button>
          <Button disabled={save.isPending} onClick={close}>
            انصراف
          </Button>
        </footer>
      </form>
    </Dialog>
  );
}

export default function TalentPools({ scope, jobs, poolId }: Props) {
  const list = useQuery({
    queryKey: ["pools", scope, "directory"],
    queryFn: ({ signal }) => collect<Pool>(root, signal),
    retry: false,
  });
  const [editor, setEditor] = useState<Pool | null | undefined>();
  const [find, setFind] = useState("");
  const go = useNavigate(),
    cache = useQueryClient(),
    { showToast } = useToast();
  if (list.isPending) return <Loading />;
  if (list.isError)
    return (
      <Problem retry={() => void list.refetch()}>{failure(list.error)}</Problem>
    );
  const pools = list.data,
    pool = pools.find((p) => p.id === poolId);
  if (poolId && !pool)
    return (
      <Problem>
        استخر فعال پیدا نشد یا دسترسی ندارید.{" "}
        <Link to="/talent/pools">همهٔ استخرها</Link>
      </Problem>
    );
  const filtered = pools.filter((p) =>
    p.name.toLocaleLowerCase().includes(find.trim().toLocaleLowerCase()),
  );
  return (
    <div className="pool-work">
      <div className="page-heading">
        {pool && (
          <Link
            className="ui-button"
            aria-label="بازگشت به استخرها"
            to="/talent/pools"
          >
            <ArrowRight size={18} />
          </Link>
        )}
        <h1>
          {pool?.name ?? "استخرهای استعداد"}{" "}
          <span className="number-pill">
            {num.format(pool ? pool.member_count : pools.length)}{" "}
            {pool ? "عضو" : "استخر"}
          </span>
        </h1>
        {pool && (
          <Button onClick={() => setEditor(pool)}>
            <Pencil size={16} />
            ویرایش
          </Button>
        )}
        <Button primary={!pool} onClick={() => setEditor(null)}>
          <FolderPlus size={17} />
          استخر جدید
        </Button>
      </div>
      {pool?.description && <p className="pool-desc">{pool.description}</p>}
      {editor !== undefined && (
        <Editor
          pool={editor ?? undefined}
          close={() => setEditor(undefined)}
          saved={(p) => {
            cache.setQueryData<Pool[]>(["pools", scope, "directory"], (old) => [
              p,
              ...(old ?? []).filter((x) => x.id !== p.id),
            ]);
            void cache.invalidateQueries({ queryKey: ["pools", scope] });
            void cache.invalidateQueries({
              queryKey: ["campaign-pools", scope],
            });
            setEditor(undefined);
            setFind("");
            go("/talent/pools/" + p.id);
            showToast("استخر ذخیره شد.", "success");
          }}
        />
      )}
      {pool ? (
        <Directory
          key={pool.id}
          pool={pool}
          pools={pools}
          jobs={jobs}
          scope={scope}
        />
      ) : (
        <>
          <section className="pool-list">
            <div className="pool-tools">
              <label className="finder">
                <Search size={18} />
                <input
                  aria-label="جست‌وجوی استخر"
                  placeholder="جست‌وجوی استخر…"
                  type="search"
                  value={find}
                  onChange={(e) => setFind(e.target.value)}
                />
              </label>
              <span>تعداد اعضای قابل مشاهده</span>
            </div>
            {filtered.map((p) => (
              <article key={p.id}>
                <Link to={"/talent/pools/" + p.id}>
                  <span className="folder-icon">
                    <Folder size={21} />
                  </span>
                  <div>
                    <strong>{p.name}</strong>
                    {p.description && <p>{p.description}</p>}
                  </div>
                  <span className="pool-count">
                    <UsersRound size={16} />
                    {num.format(p.member_count)} نفر
                  </span>
                  <ChevronLeft size={17} />
                </Link>
                <Button
                  aria-label={"ویرایش " + p.name}
                  onClick={() => setEditor(p)}
                >
                  <Pencil size={16} />
                </Button>
              </article>
            ))}
            {!filtered.length && (
              <EmptyState
                icon={Folder}
                title={
                  find
                    ? "استخری با این نام پیدا نشد."
                    : "برای دسته‌بندی کارجویان، اولین استخر را بسازید."
                }
              >
                {find ? (
                  <Button onClick={() => setFind("")}>نمایش همه استخرها</Button>
                ) : (
                  <Button onClick={() => setEditor(null)}>
                    ساخت اولین استخر
                  </Button>
                )}
              </EmptyState>
            )}
          </section>
        </>
      )}
    </div>
  );
}

type Operation = { action: Action; rows: Member[] };
function Directory({
  pool,
  pools,
  scope,
  jobs,
}: {
  pool: Pool;
  pools: Pool[];
  scope: string;
  jobs: Job[];
}) {
  const [filters, setFilters] = useState<Filters>(initial),
    [input, setInput] = useState(""),
    [expanded, setExpanded] = useState(false);
  const [adding, setAdding] = useState(false),
    [selected, setSelected] = useState<Map<string, Member>>(new Map());
  const [opened, open] = useState<Member>();
  const [operation, setOperation] = useState<Operation>(),
    [destination, setDestination] = useState(""),
    [menu, setMenu] = useState<Member>();
  const cache = useQueryClient(),
    { showToast } = useToast();
  const navigate = useNavigate();
  function goPool(id: string) {
    navigate("/talent/pools/" + id);
  }
  const prefix = ["directory", scope, pool.id];
  const sourcesQuery = useQuery({
    queryKey: [...prefix, "sources"],
    queryFn: ({ signal }) =>
      apiRequest<string[]>(root + pool.id + "/sources/", { signal }),
  });
  const tags = useQuery({
    queryKey: ["tags", scope],
    queryFn: ({ signal }) =>
      collect<{ id: string; name: string }>("/candidate-tags/", signal),
    enabled: expanded && !adding,
  });
  const bad =
    filters.minimum !== undefined &&
    filters.maximum !== undefined &&
    filters.minimum > filters.maximum;
  const result = useInfiniteQuery({
    queryKey: [...prefix, adding, filters],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      directory(pool.id, filters, adding, pageParam, signal),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: !bad,
    retry: false,
    staleTime: 15000,
    gcTime: 60000,
  });
  const rows = useMemo(() => {
    const ids = new Set<string>();
    return (result.data?.pages ?? [])
      .flatMap((p) => p.items)
      .filter((m) => !ids.has(m.id) && ids.add(m.id));
  }, [result.data]);
  const waiting = filters.search !== input.trim();
  useEffect(() => {
    const t = setTimeout(
      () =>
        setFilters((x) =>
          x.search === input.trim() ? x : { ...x, search: input.trim() },
        ),
      300,
    );
    return () => clearTimeout(t);
  }, [input]);
  function change(patch: Partial<Filters>) {
    setSelected(new Map());
    setFilters((f) => ({ ...f, ...patch }));
  }
  function reset() {
    setInput("");
    setFilters(initial);
    setSelected(new Map());
  }
  function switchMode() {
    setAdding(!adding);
    setExpanded(false);
    reset();
  }
  const mutation = useMutation({
    mutationFn: (op: Operation) =>
      bulk(pool.id, op.action, op.rows, destination),
    onSuccess: async (data) => {
      setOperation(undefined);
      setSelected(new Map());
      if (adding) switchMode();
      showToast(
        "عضویت " + num.format(data.affected) + " نفر به‌روز شد.",
        "success",
      );
      await Promise.all(
        ["directory", "pools", "campaign-pools"].map((key) =>
          cache.invalidateQueries({ queryKey: [key, scope] }),
        ),
      );
    },
    onError: () => {
      void cache.invalidateQueries({ queryKey: prefix });
    },
  });
  const targets = pools.filter((p) => p.id !== pool.id);
  function confirm(action: Action, items = Array.from(selected.values())) {
    setMenu(undefined);
    mutation.reset();
    setDestination("");
    setOperation({ action, rows: items });
  }
  function toggle(m: Member) {
    if (!m.candidate_id) return;
    setSelected((prev) => {
      const next = new Map(prev);
      if (next.has(m.id)) next.delete(m.id);
      else if (next.size < 200) {
        if (adding)
          for (const [id, old] of next)
            if (old.candidate_id === m.candidate_id) next.delete(id);
        next.set(m.id, m);
      }
      return next;
    });
  }
  const numeric = (key: "minimum" | "maximum", title: string) => (
    <label>
      {title}
      <input
        type="number"
        min={0}
        max={100}
        value={filters[key] ?? ""}
        onChange={(e) =>
          change({
            [key]:
              e.target.value === ""
                ? undefined
                : Math.min(100, Math.max(0, +e.target.value)),
          })
        }
      />
    </label>
  );
  const count =
    Object.keys(filters).filter(
      (k) =>
        !["search", "sort", "consent"].includes(k) &&
        filters[k as keyof Filters] !== undefined,
    ).length + Number(filters.consent !== "all");
  const chosen = Array.from(selected.values());
  const stale = chosen.some((x) => !rows.some((r) => r.id === x.id));
  const hasFilters = !!filters.search || count > 0;
  return (
    <>
      <div className="pool-sub">
        <div>
          <h2>{adding ? "افزودن از درخواست‌های استخدام" : "اعضای استخر"}</h2>
          <p>
            {adding
              ? "از هر کارجو یک درخواست انتخاب کنید. رضایت عضویت جداگانه بررسی می‌شود."
              : "نام، برچسب و امتیاز اعضا فقط با رضایت معتبر نمایش داده می‌شود."}
          </p>
        </div>
        <Button primary={!adding} onClick={switchMode}>
          {adding ? (
            <>
              <ArrowRight size={16} />
              بازگشت به اعضا
            </>
          ) : (
            <>
              <UserPlus size={17} />
              افزودن عضو
            </>
          )}
        </Button>
      </div>
      <section className="pool-panel">
        <div className="pool-tools">
          <label className="finder">
            <Search size={17} />
            <input
              aria-label="جست‌وجوی نام"
              autoComplete="off"
              type="search"
              maxLength={120}
              placeholder="جست‌وجوی نام کارجو…"
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                setSelected(new Map());
              }}
            />
          </label>
          <Button
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            <Filter size={16} />
            فیلترها {count > 0 && num.format(count)}
          </Button>
          <select
            aria-label="مرتب‌سازی"
            value={filters.sort}
            onChange={(e) => change({ sort: e.target.value })}
          >
            <option value="newest">تازه‌ترین</option>
            <option value="oldest">قدیمی‌ترین</option>
            <option value="highest">بالاترین امتیاز</option>
            <option value="lowest">کمترین امتیاز</option>
          </select>
          {hasFilters && (
            <Button onClick={reset}>
              <X size={14} />
              پاک کردن فیلترها
            </Button>
          )}
        </div>
        {expanded && (
          <div className="pool-filters">
            <label>
              استخر
              <select value={pool.id} onChange={(e) => goPool(e.target.value)}>
                {pools.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            {!adding && (
              <>
                <label>
                  منبع عضویت
                  <select
                    value={filters.source ?? ""}
                    onChange={(e) =>
                      change({ source: e.target.value || undefined })
                    }
                  >
                    <option value="">همه منابع</option>
                    {sourcesQuery.data?.map((s) => (
                      <option key={s} value={s}>
                        {displaySource(s)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  برچسب
                  <select
                    value={filters.tag ?? ""}
                    onChange={(e) =>
                      change({ tag: e.target.value || undefined })
                    }
                  >
                    <option value="">همه برچسب‌ها</option>
                    {tags.data?.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  رضایت
                  <select
                    value={filters.consent}
                    onChange={(e) => change({ consent: e.target.value })}
                  >
                    <option value="all">همه وضعیت‌ها</option>
                    <option value="valid">معتبر</option>
                    <option value="pending">در انتظار</option>
                  </select>
                </label>
              </>
            )}
            <label>
              آگهی فعال
              <select
                value={filters.job ?? ""}
                onChange={(e) => change({ job: e.target.value || undefined })}
              >
                <option value="">همه آگهی‌ها</option>
                {jobs.map((j) => (
                  <option key={j.job_id} value={j.job_id}>
                    {j.title}
                  </option>
                ))}
              </select>
            </label>
            {numeric("minimum", "حداقل امتیاز")}
            {numeric("maximum", "حداکثر امتیاز")}
            {!adding && (tags.isError || sourcesQuery.isError) && (
              <Problem
                retry={() => {
                  void tags.refetch();
                  void sourcesQuery.refetch();
                }}
              >
                بارگیری فیلترها ناموفق بود.
              </Problem>
            )}
          </div>
        )}
        {selected.size > 0 && (
          <div className="selection-bar">
            <span role="status">
              {num.format(selected.size)} انتخاب از سقف ۲۰۰
            </span>
            {adding ? (
              <Button primary disabled={stale} onClick={() => confirm("add")}>
                افزودن انتخاب‌شده‌ها
              </Button>
            ) : (
              <>
                <Button
                  disabled={stale || !targets.length}
                  onClick={() => confirm("move")}
                >
                  <ArrowLeftRight size={15} />
                  انتقال
                </Button>
                <Button disabled={stale} onClick={() => confirm("remove")}>
                  <Trash2 size={15} />
                  حذف عضویت
                </Button>
              </>
            )}
            <Button onClick={() => setSelected(new Map())}>لغو انتخاب</Button>
            {stale && (
              <span role="alert">
                فهرست تغییر کرده است. دوباره انتخاب کنید.
              </span>
            )}
          </div>
        )}
        {bad ? (
          <Problem>حداقل امتیاز از حداکثر بیشتر است.</Problem>
        ) : waiting || result.isPending ? (
          <Loading />
        ) : result.isError && !result.isFetchNextPageError ? (
          <Problem retry={() => void result.refetch()}>
            {failure(result.error)}
          </Problem>
        ) : !rows.length ? (
          <EmptyState
            icon={UsersRound}
            title={
              hasFilters
                ? "نتیجه‌ای با این فیلترها پیدا نشد."
                : adding
                  ? "درخواست دیگری برای افزودن موجود نیست."
                  : "هنوز عضوی در این استخر نیست."
            }
          >
            {hasFilters ? (
              <Button onClick={reset}>نمایش همه</Button>
            ) : (
              <Button onClick={switchMode}>
                {adding ? "مشاهده فهرست اعضا" : "انتخاب از درخواست‌های استخدام"}
              </Button>
            )}
          </EmptyState>
        ) : (
          <MemberTable
            key={JSON.stringify([filters, adding])}
            {...{ rows, selected, toggle, adding }}
            sort={filters.sort}
            sortBy={(sort) => change({ sort })}
            open={open}
            menu={setMenu}
            selectAll={setSelected}
            more={result.hasNextPage}
            fetching={result.isFetching}
            failed={result.isFetchNextPageError}
            next={() => void result.fetchNextPage({ cancelRefetch: false })}
          />
        )}
      </section>
      {opened && (
        <CandidateDrawer
          key={opened.id}
          scope={scope}
          pool={pool}
          member={opened}
          close={() => open(undefined)}
          move={
            opened.candidate_id && targets.length
              ? () => {
                  open(undefined);
                  confirm("move", [opened]);
                }
              : undefined
          }
          remove={() => {
            open(undefined);
            confirm("remove", [opened]);
          }}
        />
      )}
      {menu && (
        <Dialog title={label(menu)} onClose={() => setMenu(undefined)}>
          <div className="pool-form">
            <Button
              onClick={() => {
                toggle(menu);
                setMenu(undefined);
              }}
            >
              {selected.has(menu.id) ? "لغو انتخاب" : "انتخاب عضو"}
            </Button>
            <Button
              disabled={!targets.length}
              onClick={() => confirm("move", [menu])}
            >
              انتقال به استخر دیگر
            </Button>
            <Button onClick={() => confirm("remove", [menu])}>
              حذف از این استخر
            </Button>
          </div>
        </Dialog>
      )}
      {operation && (
        <Dialog
          title={
            {
              add: "تأیید افزودن",
              remove: "تأیید حذف عضویت",
              move: "انتقال اعضا",
            }[operation.action]
          }
          busy={mutation.isPending}
          onClose={() => setOperation(undefined)}
        >
          <div className="pool-form">
            <p>
              {num.format(operation.rows.length)} نفر · {pool.name}
            </p>
            <p>
              {operation.action === "remove"
                ? "فقط عضویت در این استخر پایان می‌یابد. پروندهٔ استخدام حذف نمی‌شود."
                : "عضویت در مقصد با وضعیت در انتظار رضایت ایجاد می‌شود."}
            </p>
            {operation.action === "move" && (
              <label>
                استخر مقصد
                <select
                  data-start
                  value={destination}
                  onChange={(e) => setDestination(e.target.value)}
                >
                  <option value="">انتخاب کنید</option>
                  {targets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {mutation.error && <Problem>{failure(mutation.error)}</Problem>}
            <footer>
              <Button
                primary
                disabled={
                  mutation.isPending ||
                  (operation.action === "move" && !destination)
                }
                onClick={() => mutation.mutate(operation)}
              >
                {mutation.isPending ? "در حال ثبت…" : "تأیید نهایی"}
              </Button>
              <Button
                disabled={mutation.isPending}
                onClick={() => setOperation(undefined)}
              >
                انصراف
              </Button>
            </footer>
          </div>
        </Dialog>
      )}
    </>
  );
}

type TableProps = {
  rows: Member[];
  selected: Map<string, Member>;
  adding: boolean;
  toggle: (m: Member) => void;
  selectAll: (s: Map<string, Member>) => void;
  open: (m: Member) => void;
  menu: (m: Member) => void;
  more: boolean;
  fetching: boolean;
  failed: boolean;
  next: () => void;
  sort: string;
  sortBy: (s: string) => void;
};
function MemberTable({
  rows,
  selected,
  adding,
  toggle,
  selectAll,
  menu,
  open,
  more,
  fetching,
  failed,
  next,
  sort,
  sortBy,
}: TableProps) {
  const viewport = useRef<HTMLDivElement>(null);
  const [focus, setFocus] = useState(-1);
  const all = useRef<HTMLInputElement>(null);
  const eligible = useMemo(() => rows.filter((r) => r.candidate_id), [rows]);
  const checked =
    eligible.length > 0 && eligible.every((r) => selected.has(r.id));
  useEffect(() => {
    if (all.current) all.current.indeterminate = selected.size > 0 && !checked;
  }, [selected, checked]);
  const virtual = useVirtualizer({
    count: rows.length,
    getScrollElement: () => viewport.current,
    estimateSize: () => 64,
    overscan: 8,
    getItemKey: useCallback((i: number) => rows[i].id, [rows]),
    scrollMargin: 44,
    rangeExtractor: useCallback(
      (range: Parameters<typeof defaultRangeExtractor>[0]) => {
        const indexes = defaultRangeExtractor(range);
        if (focus >= 0 && focus < rows.length && !indexes.includes(focus))
          return [...indexes, focus].sort((a, b) => a - b);
        return indexes;
      },
      [focus, rows.length],
    ),
  });
  const visible = virtual.getVirtualItems();
  const end = virtual.range?.endIndex ?? 0;
  useEffect(() => {
    if (end >= rows.length - 18 && more && !failed && !fetching) next();
  }, [end, rows.length, more, failed, fetching, next]);
  function head(key: string, asc: string, desc: string) {
    return (
      <th
        scope="col"
        aria-sort={
          sort === asc ? "ascending" : sort === desc ? "descending" : "none"
        }
      >
        <button onClick={() => sortBy(sort === desc ? asc : desc)}>
          {key} {sort === asc ? "↑" : sort === desc ? "↓" : "↕"}
        </button>
      </th>
    );
  }
  let offset = 0;
  return (
    <>
      <div
        className="member-scroll"
        ref={viewport}
        role="region"
        tabIndex={0}
        aria-label="جدول قابل پیمایش کارجویان"
        onBlurCapture={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null))
            setFocus(-1);
        }}
        onFocusCapture={(e) =>
          setFocus(Number(e.target.closest("tr")?.dataset.index ?? -1))
        }
        onKeyDown={(e) => {
          if (!["ArrowUp", "ArrowDown"].includes(e.key) || focus < 0) return;
          e.preventDefault();
          const step = e.key === "ArrowUp" ? -1 : 1;
          let i = focus + step;
          const onName = (e.target as HTMLElement).closest(".crm-trigger");
          while (!onName && rows[i] && !rows[i].candidate_id) i += step;
          if (!rows[i]) return;
          virtual.scrollToIndex(i, { align: "center" });
          requestAnimationFrame(() =>
            viewport.current
              ?.querySelector<HTMLInputElement>(
                'tr[data-index="' +
                  i +
                  '"] ' +
                  (onName ? ".crm-trigger" : "input"),
              )
              ?.focus({ preventScroll: true }),
          );
        }}
      >
        <table
          className="member-grid"
          aria-rowcount={more ? -1 : rows.length + 1}
        >
          <caption className="sr-only">
            کارجویان به ترتیب انتخابی، امتیاز هوش مصنوعی درخواست استخدام
          </caption>
          <colgroup>
            {[44, 210, 175, 148, 115, 100, 124, 134, 54].map((width) => (
              <col key={width} style={{ width }} />
            ))}
          </colgroup>
          <thead>
            <tr aria-rowindex={1}>
              <th scope="col">
                {!adding && (
                  <input
                    type="checkbox"
                    ref={all}
                    checked={checked}
                    aria-label="انتخاب تمام اعضای قابل انتخاب بارگیری‌شده"
                    disabled={!eligible.length || eligible.length > 200}
                    onChange={() =>
                      selectAll(
                        checked
                          ? new Map()
                          : new Map(eligible.map((m) => [m.id, m])),
                      )
                    }
                  />
                )}
              </th>
              <th scope="col">کارجو</th>
              <th scope="col">آگهی مرتبط</th>
              <th scope="col">برچسب‌ها</th>
              <th scope="col">{adding ? "منبع جذب" : "منبع عضویت"}</th>
              {head("امتیاز", "lowest", "highest")}
              <th scope="col">وضعیت</th>
              {head(
                adding ? "تاریخ درخواست" : "تاریخ عضویت",
                "oldest",
                "newest",
              )}
              <th scope="col">
                <span className="sr-only">عملیات</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {visible.map((v) => {
              const m = rows[v.index],
                gap = v.start - 44 - offset;
              offset = v.end - 44;
              return (
                <Fragment key={v.key}>
                  {gap > 0 && <Spacer height={gap} />}
                  <tr
                    data-index={v.index}
                    ref={virtual.measureElement}
                    aria-rowindex={v.index + 2}
                    data-selected={selected.has(m.id)}
                  >
                    <td>
                      {m.candidate_id && (
                        <input
                          type="checkbox"
                          aria-label={"انتخاب " + label(m)}
                          checked={selected.has(m.id)}
                          disabled={!selected.has(m.id) && selected.size >= 200}
                          onChange={() => toggle(m)}
                        />
                      )}
                    </td>
                    <Cells member={m} adding={adding} open={open} />
                    <td>
                      {m.candidate_id && !adding && (
                        <Button
                          aria-label={"عملیات " + label(m)}
                          onClick={() => menu(m)}
                        >
                          <MoreHorizontal size={17} />
                        </Button>
                      )}
                    </td>
                  </tr>
                </Fragment>
              );
            })}
            <Spacer height={Math.max(0, virtual.getTotalSize() - offset)} />
          </tbody>
        </table>
      </div>
      <div className="table-foot">
        <span role="status">
          {num.format(rows.length)} ردیف بارگیری شده{" "}
          {fetching ? " · در حال دریافت…" : more ? "" : " · پایان فهرست"}
        </span>
        {!adding && (
          <span>
            {eligible.length > 200
              ? "سقف انتخاب گروهی ۲۰۰ نفر است"
              : "انتخاب همه فقط برای اعضای قابل انتخاب بارگیری‌شده"}
          </span>
        )}
        {more && (
          <Button disabled={fetching} onClick={next}>
            {failed ? "تلاش مجدد" : "بارگیری بیشتر"}
          </Button>
        )}
      </div>
    </>
  );
}
function Spacer({ height }: { height: number }) {
  return (
    <tr aria-hidden className="spacer">
      <td colSpan={9} style={{ height }} />
    </tr>
  );
}
const Cells = memo(function Cells({
  open,
  member: m,
  adding,
}: {
  member: Member;
  open: (m: Member) => void;
  adding: boolean;
}) {
  const valid = m.consent_state === "granted" || m.consent_state === "expiring";
  return (
    <>
      <th scope="row">
        <div className="person">
          <span aria-hidden>{m.name?.[0] ?? "–"}</span>
          {adding ? (
            <bdi title={label(m)}>{label(m)}</bdi>
          ) : (
            <button
              type="button"
              className="crm-trigger"
              aria-haspopup="dialog"
              aria-label={"پرونده " + label(m)}
              onClick={() => open(m)}
            >
              <bdi title={label(m)}>{label(m)}</bdi>
            </button>
          )}
        </div>
      </th>
      <td title={m.job ?? ""}>
        <bdi>{m.job ?? "—"}</bdi>
      </td>
      <td title={m.tags.join("، ")}>
        {m.tags.length ? (
          <span className="tag">
            {m.tags[0]}{" "}
            {m.tags.length > 1 && "+" + num.format(m.tags.length - 1)}
          </span>
        ) : (
          "—"
        )}
      </td>
      <td>
        <bdi>{displaySource(m.source)}</bdi>
      </td>
      <td>{m.score === null ? "—" : num.format(m.score) + "٪"}</td>
      <td>
        {adding ? (
          "متقاضی"
        ) : (
          <span className={"consent " + (valid ? "valid" : "")}>
            {valid && <Check size={14} />}
            {valid
              ? m.consent_state === "expiring"
                ? "رو به پایان"
                : "رضایت دارد"
              : "در انتظار"}
          </span>
        )}
      </td>
      <td>{date.format(new Date(m.added_at))}</td>
    </>
  );
});
