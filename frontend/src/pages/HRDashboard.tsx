import JobWorkspace from "../components/jobs/JobWorkspace";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import KanbanBoard from "../components/KanbanBoard";
import DossierBatchWorkspace from "../components/DossierBatchWorkspace";
const TodayInterviewsPanel=lazy(()=>import("../components/interview/TodayInterviewsPanel"));
const AnalyticsDashboard = lazy(
  () => import("../components/analytics/AnalyticsDashboard"),
);
const Campaigns = lazy(() => import("../components/campaigns/Campaigns"));
const Referrals = lazy(() => import("./Referrals"));
const Sourcing = lazy(() => import("../components/sourcing/Sourcing"));
const SuggestedTalent = lazy(
  () => import("../components/jobs/SuggestedTalent"),
);
import NotificationsPanel from "../components/notifications/NotificationsPanel";
import JobCreateForm from "../components/jobs/JobCreateForm";
import { useNotifications } from "../hooks/useNotifications";
import { useToast } from "../context/ToastContext";
import { fetchActiveJobs } from "../services/jobsApi";
import { useAppSelector } from "../store/hooks";
import type { Job } from "../types/job";

import { Link, useLocation, useNavigate, matchPath } from "react-router-dom";
import {
  Bell,
  BriefcaseBusiness,
  CalendarDays,
  ChartNoAxesCombined,
  CheckCheck,
  ChevronDown,
  ChevronLeft,
  ClipboardList,
  Columns3,
  ContactRound,
  FilePlus2,
  Handshake,
  Inbox,
  Layers3,
  LogOut,
  MailPlus,
  Menu as Bars,
  PanelRightClose,
  PanelRightOpen,
  Send,
  ShieldCheck,
  Sparkles,
  UserRound,
  UsersRound,
  WalletCards,
  type LucideIcon,
} from "lucide-react";
import {
  Button,
  Dialog,
  Loading,
  Menu,
  Problem,
} from "../components/WorkspaceUI";
import ThemeControl from "../components/ThemeControl";
import ActiveSessionsPanel from "../components/security/ActiveSessionsPanel";
import type { CandidateTab } from "./CandidatePortal";
const CandidatePortal=lazy(()=>import("./CandidatePortal"));
const TalentPools = lazy(() => import("./TalentPools"));
const InterviewRoomPage = lazy(() => import("./InterviewRoomPage"));
const JobInvitation = lazy(() => import("./JobInvitation"));
type Entry = { path: string; label: string; icon: LucideIcon; group: string };
const hiring = "استخدام",
  talent = "ارتباط با استعدادها",
  org = "سازمان",
  personal = "فضای من";
const nav = (
  path: string,
  label: string,
  icon: LucideIcon,
  group = hiring,
): Entry => ({ path, label, icon, group });
const interview = nav("/interviews", "مصاحبه‌های امروز", CalendarDays);
const referrals = nav("/referrals", "معرفی کارکنان", Handshake, org);
const inbox = nav("/inbox", "اعلان‌ها", Inbox, personal);
const portal = [
  nav("/portal/profile", "پروفایل", UserRound, personal),
  nav("/portal/tracker", "پیگیری وضعیت", ClipboardList, personal),
  nav("/portal/offers", "صندوق پیشنهادها", MailPlus, personal),
  nav("/portal/interviews", "مصاحبه‌ها", CalendarDays, personal),
];
const management = [
  nav("/jobs", "بورد کانبان", Columns3),
  nav("/jobs/new", "ثبت آگهی", FilePlus2),
  nav("/jobs/review", "بررسی گروهی", CheckCheck),
  interview,
  nav("/jobs/suggestions", "استعدادهای پیشنهادی", Sparkles),
  nav("/talent/pools", "استخرهای استعداد", UsersRound, talent),
  nav("/talent/imports", "جذب استعداد", ContactRound, talent),
  nav("/campaigns", "کمپین‌ها", Send, talent),
  referrals,
  nav("/reports", "داشبورد تحلیلی", ChartNoAxesCombined, org),
];
const roles: Record<string, string> = {
  Admin: "مدیر سیستم",
  HR_Manager: "منابع انسانی",
  Interviewer: "مصاحبه‌کننده",
  Candidate: "کارجو",
  Employee: "کارمند",
  Finance: "امور مالی",
};

export default function HRDashboard({
  onLogout,
  invite,
}: {
  onLogout: () => void;
  invite?: string;
}) {
  const viewer = useAppSelector((s) => s.auth.user)!;
  const { role } = viewer,
    manager = role === "Admin" || role === "HR_Manager",
    candidate = role === "Candidate";
  const scope = viewer.tenant_id + "/" + viewer.id;
  const routes = [
    ...(manager
      ? management
      : candidate
        ? portal
        : role === "Interviewer"
          ? [interview, referrals]
          : role === "Employee"
            ? [nav("/referrals", "معرفی‌های من", Handshake, personal)]
            : role === "Finance"
              ? [nav("/referrals", "پاداش و پرداخت", WalletCards, personal)]
              : []),
    ...(["Employee", "Finance"].includes(role) ? [] : [inbox]),
  ];
  const { pathname, search, hash } = useLocation(),
    go = useNavigate();
  const params = new URLSearchParams(search);
  const pool = matchPath("/talent/pools/:id", pathname)?.params.id;
  const room = matchPath("/interview-room/:id", pathname)?.params.id;
  const path =
    params.get("view") === "sessions"
      ? "/account/sessions"
      : pathname === "/"
        ? manager && hash.startsWith("#sourcing-")
          ? "/talent/imports"
          : candidate && invite
            ? "/invitation"
            : routes[0].path
        : pathname.replace(/\/$/, "");
  const active =
    routes.find((item) => item.path === (pool ? "/talent/pools" : path)) ??
    (path === "/account/sessions"
      ? nav(path, "نشست‌های فعال", ShieldCheck, personal)
      : candidate && invite && path === "/invitation"
        ? nav(path, "دعوت شغلی", MailPlus, personal)
        : undefined);
  const [mini, setMini] = useState(() => {
    try {
      return localStorage.getItem("ats_nav") === "mini";
    } catch {
      return false;
    }
  });
  const [mobile, setMobile] = useState(false);
  useEffect(() => {
    if (!mobile) return;
    const resize = () => {
      if (window.innerWidth > 1100) setMobile(false);
    };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [mobile]);
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const [chosen, setChosen] = useState("");
  const {
    data: jobs = [],
    isLoading,
    isError,
    refetch,
  } = useQuery({
    queryKey: ["jobs", "active", viewer.tenant_id, viewer.id],
    queryFn: fetchActiveJobs,
    enabled: manager,
  });
  const job = params.get("job") || chosen;
  const activeJobId =
    jobs.find((j) => j.job_id === job)?.job_id ?? jobs[0]?.job_id ?? "";
  const withJob = [
    "/jobs",
    "/jobs/suggestions",
    "/jobs/review",
    "/reports",
  ].includes(path);
  const href = (p: string) =>
    p +
    (["/jobs", "/jobs/suggestions", "/jobs/review", "/reports"].includes(p) &&
    activeJobId
      ? "?job=" + activeJobId
      : "");
  const { data: notificationsData } = useNotifications(
    !["Employee", "Finance"].includes(role),
  );
  const unreadCount = notificationsData?.unread_count ?? 0;
  const previousUnreadCount = useRef<number | null>(null);

  useEffect(() => {
    if (notificationsData === undefined) return;
    if (
      previousUnreadCount.current !== null &&
      unreadCount > previousUnreadCount.current
    ) {
      const newest = notificationsData.items.find((item) => !item.is_read);
      showToast(
        newest ? newest.title : "اعلان جدید سیستم",
        newest?.category === "alert" ? "error" : "success",
      );
    }
    previousUnreadCount.current = unreadCount;
  }, [notificationsData, unreadCount, showToast]);

  useEffect(() => {
    setMobile(false);
    document.title = (active?.label ?? "سامانه جذب") + " | ATS Smart";
    document.getElementById("main-content")?.focus({ preventScroll: true });
    document.documentElement.scrollTop = 0;
  }, [path, pool, active?.label]);
  function toggle() {
    setMini(!mini);
    try {
      localStorage.setItem("ats_nav", mini ? "full" : "mini");
    } catch {
      /* ذخیره‌سازی در دسترس نیست */
    }
  }
  function sidebar(small: boolean) {
    return (
      <div className="side-inner">
        <div className="wordmark">
          <span>
            <Layers3 size={22} aria-hidden />
          </span>
          <b dir="ltr">ATS Smart</b>
        </div>
        <nav aria-label="ناوبری اصلی">
          {[...new Set(routes.map((r) => r.group))].map((group) => (
            <section key={group}>
              <h2>{group}</h2>
              {routes
                .filter(
                  (r) => r.group === group && r.path !== "/jobs/suggestions",
                )
                .map(({ path: p, icon: Icon, label }) => (
                  <Link
                    aria-current={
                      active?.path === p ||
                      (p === "/jobs" && path === "/jobs/suggestions")
                        ? "page"
                        : undefined
                    }
                    aria-label={label}
                    data-tip={label}
                    onFocus={(e) =>
                      e.currentTarget.style.setProperty(
                        "--tip-y",
                        e.currentTarget.getBoundingClientRect().top + "px",
                      )
                    }
                    onMouseEnter={(e) =>
                      e.currentTarget.style.setProperty(
                        "--tip-y",
                        e.currentTarget.getBoundingClientRect().top + "px",
                      )
                    }
                    key={p}
                    to={href(p)}
                    onClick={() => setMobile(false)}
                  >
                    <Icon aria-hidden size={19} />
                    <span>{label}</span>
                    {p === "/inbox" && unreadCount > 0 && (
                      <b>{unreadCount.toLocaleString("fa")}</b>
                    )}
                  </Link>
                ))}
            </section>
          ))}
        </nav>
        {!small && (
          <button
            className="nav-toggle"
            onClick={toggle}
            aria-label={mini ? "باز کردن نوار کناری" : "جمع کردن نوار کناری"}
            aria-expanded={!mini}
          >
            {mini ? <PanelRightOpen /> : <PanelRightClose />}
            <span>جمع کردن نوار</span>
          </button>
        )}
      </div>
    );
  }
  function created(j: Job) {
    resetForm((n) => n + 1);
    void queryClient.invalidateQueries({ queryKey: ["jobs", "active"] });
    setChosen(j.job_id);
    go("/jobs?job=" + j.job_id);
  }
  const [createdCount, resetForm] = useState(0);
  const visited = useRef(new Set<string>());
  useEffect(() => {
    visited.current.add(path);
  }, [path]);
  const keep = (p: string, node: React.ReactNode) =>
    path === p || visited.current.has(p) ? (
      <div key={p} hidden={path !== p}>
        <Suspense fallback={<Loading />}>{node}</Suspense>
      </div>
    ) : null;
  if (room && !["Employee", "Finance"].includes(role))
    return (
      <Suspense fallback={<Loading />}>
        <InterviewRoomPage interviewId={room} />
      </Suspense>
    );
  return (
    <div dir="rtl" className={"workspace" + (mini ? " mini" : "")}>
      <a href="#main-content" className="skip-work">
        رفتن به محتوای اصلی
      </a>
      <aside className="rail">{sidebar(false)}</aside>
      {mobile && (
        <Dialog
          title="بخش‌های سامانه"
          className="nav-sheet"
          onClose={() => setMobile(false)}
        >
          {sidebar(true)}
        </Dialog>
      )}
      <div className="work-area">
        <header className="work-bar">
          <Button
            className="mobile-toggle"
            aria-label="باز کردن منو"
            aria-haspopup="dialog"
            aria-expanded={mobile}
            onClick={() => setMobile(true)}
          >
            <Bars size={20} />
          </Button>
          <nav aria-label="مسیر صفحه" className="crumbs">
            <span>{active?.group}</span>
            <ChevronLeft size={15} aria-hidden />
            <strong>
              {path === "/jobs" && active
                ? "مراحل استخدام"
                : (active?.label ?? "دسترسی محدود")}
            </strong>
          </nav>
          {!["Employee", "Finance"].includes(role) && (
            <Link
              className="bell"
              title="صندوق اعلان‌ها"
              aria-label={`صندوق اعلان‌ها، ${unreadCount} خوانده‌نشده`}
              to="/inbox"
            >
              <Bell size={19} aria-hidden />
              {unreadCount > 0 && <i />}
            </Link>
          )}
          <Menu
            label={"حساب کاربری " + roles[role]}
            trigger={
              <>
                <span className="monogram">
                  <UserRound size={18} />
                </span>
                <strong>{roles[role]}</strong>
                <ChevronDown size={16} />
              </>
            }
          >
            <bdi>{viewer.email}</bdi>
            <ThemeControl />
            <Link to="/account/sessions">
              <ShieldCheck size={17} />
              نشست‌های فعال
            </Link>
            <button onClick={onLogout}>
              <LogOut size={17} />
              خروج
            </button>
          </Menu>
        </header>
        <main id="main-content" tabIndex={-1}>
          {active && manager && withJob && (
            <div className="page-heading" data-job={path==="/jobs"||path==="/jobs/suggestions"}>
              <h1 className={path==="/jobs"||path==="/jobs/suggestions"?"sr-only":undefined}>{active.label}</h1>
              {isError ? (
                <Problem retry={() => void refetch()}>
                  دریافت آگهی‌ها ممکن نشد.
                </Problem>
              ) : (
                <label className="job-picker">
                  <BriefcaseBusiness aria-hidden size={18} />
                  <span className="sr-only">آگهی شغلی</span>
                  <select
                    id="job-select"
                    aria-label="آگهی شغلی"
                    value={activeJobId}
                    disabled={!jobs.length}
                    onChange={(e) => {
                      setChosen(e.target.value);
                      go(path + "?job=" + e.target.value);
                    }}
                  >
                    {!jobs.length && (
                      <option value="">
                        {isLoading ? "در حال دریافت…" : "آگهی فعالی نیست"}
                      </option>
                    )}
                    {jobs.map((j) => (
                      <option key={j.job_id} value={j.job_id}>
                        {j.title}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {path === "/jobs" && (
                <Link className="ui-button primary" to="/jobs/new">
                  <FilePlus2 size={17} />
                  {!isLoading && !jobs.length ? "ثبت اولین آگهی" : "ثبت آگهی"}
                </Link>
              )}
            </div>
          )}
          {manager &&
            !isError &&
            (path === "/jobs" || path === "/jobs/suggestions") &&
            jobs
              .filter((j) => j.job_id === activeJobId)
              .map((j) => <JobWorkspace key={j.job_id} job={j} view={path} />)}
          <Suspense fallback={<Loading />}>
            {!active ? (
              <Problem>
                دسترسی به این صفحه ممکن نیست.{" "}
                <Link className="source-link" to={routes[0].path}>
                  بازگشت به فضای کار
                </Link>
              </Problem>
            ) : (
              <>
                {path === "/inbox" && <NotificationsPanel />}
                {path === "/account/sessions" && (
                  <>
                    <Link className="ui-button" to={routes[0].path}>
                      بازگشت
                    </Link>
                    <ActiveSessionsPanel />
                  </>
                )}
                {path === "/referrals" && <Referrals />}
                {path === "/interviews" && <TodayInterviewsPanel />}
                {candidate && path.startsWith("/portal/") && (
                  <h1 className="portal-title">پورتال کارجو</h1>
                )}
                {candidate && path === "/invitation" && invite && (
                  <JobInvitation token={invite} account={viewer.id} />
                )}
                {manager && (
                  <>
                    {withJob && isLoading ? (
                      <Loading />
                    ) : (
                      path === "/jobs" &&
                      !isError && (
                        <KanbanBoard
                          key={activeJobId}
                          jobId={activeJobId}
                          scope={scope}
                        />
                      )
                    )}
                    {path === "/jobs/suggestions" && (
                      <SuggestedTalent
                        key={activeJobId}
                        jobId={activeJobId}
                        scope={scope}
                      />
                    )}
                    {path === "/jobs/review" && (
                      <DossierBatchWorkspace
                        key={activeJobId}
                        jobId={activeJobId}
                      />
                    )}
                    {path === "/reports" && (
                      <AnalyticsDashboard jobId={activeJobId} />
                    )}
                    {active.path === "/talent/pools" && (
                      <TalentPools poolId={pool} scope={scope} jobs={jobs} />
                    )}
                    {path === "/talent/imports" && <Sourcing />}
                  </>
                )}
              </>
            )}
          </Suspense>
          {candidate &&
            portal.map((p) =>
              keep(
                p.path,
                <CandidatePortal
                  route={p.path.split("/")[2] as CandidateTab}
                />,
              ),
            )}
          {manager &&
            keep(
              "/campaigns",
              <Campaigns
                scope={scope}
                jobs={jobs}
                visible={path === "/campaigns"}
              />,
            )}
          {manager &&
            keep(
              "/jobs/new",
              <JobCreateForm key={createdCount} onCreated={created} />,
            )}
        </main>
      </div>
    </div>
  );
}
