import { useRef, useState, lazy, Suspense } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";
import { Button, Dialog, Loading, Problem, EmptyState } from "../WorkspaceUI";
import {
  RefreshCw,
  Send,
  History,
  UsersRound,
  ContactRound,
} from "lucide-react";
const Drawer = lazy(() => import("../CandidateDrawer"));
type Invitation = {
  id: string;
  candidate_id?: string;
  sourced_id?: string;
  state: string;
  created_at: string;
  expires_at: string;
};
type Person = {
  candidate_id: string | null;
  sourced_id: string | null;
  name: string;
  rank: number;
  score: number;
  membership?: { id: string; pool_id: string; name: string };
  transferable_skills?: { source: string; target: string; evidence: string }[];
  can_invite: boolean;
  invitation: Invitation | null;
  evidence: {
    reasons: string[];
    missing_skills: string[];
    matched_skills: string[];
    semantic_bonus?: number;
  };
};
type Report = {
  status: string;
  completed_at?: string;
  revision: string;
  items: Person[];
  invitations: Invitation[];
};
const labels: Record<string, string> = {
  queued: "در صف ارسال",
  sending: "در حال ارسال",
  sent: "پذیرفته‌شده توسط سرویس ایمیل",
  accepted: "دعوت پذیرفته شد",
  rejected: "دعوت رد شد",
  invalid: "نامعتبر",
  failed: "ارسال ناموفق",
  expired: "منقضی",
  uncertain: "وضعیت ارسال نامشخص",
  blocked: "توقف دعوت‌ها",
  processing: "در حال تطبیق رزومه‌ها…",
  retrying: "در انتظار تلاش مجدد",
  not_started: "این آگهی هنوز ارزیابی نشده است.",
};

const keyOf = (p: Person) => p.candidate_id || p.sourced_id;
const date = (v: string) =>
  new Date(v).toLocaleString("fa-IR", {
    dateStyle: "medium",
    timeStyle: "short",
  });
export default function SuggestedTalent({
  jobId,
  scope,
}: {
  jobId: string;
  scope: string;
}) {
  const base = "/jobs/" + jobId + "/";
  const [choice, choose] = useState<{ id: string | null; revision: string }>();
  const [drawer, open] = useState<string | null>();
  const [notice, setNotice] = useState("");
  const history = useRef<HTMLElement>(null);
  const sending = useRef(false);
  const report = useQuery({
    queryKey: ["suggested-talent", scope, jobId],
    enabled: !!jobId,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      apiRequest<Report>(base + "suggested-talent/", { signal }),
    refetchInterval: (q) =>
      q.state.status === "error"
        ? false
        : q.state.data &&
            (["processing", "retrying"].includes(q.state.data.status) ||
              q.state.data.invitations.some((i) =>
                ["queued", "sending"].includes(i.state),
              ))
          ? 5000
          : 30000,
  });
  const data = report.isError ? undefined : report.data;
  const items = data?.status === "ready" ? data.items.slice(0, 20) : [];
  const membership = items.find((p) => keyOf(p) === drawer)?.membership;
  const selected =
    choice && choice.revision === data?.revision
      ? items.find((p) => keyOf(p) === choice.id && p.can_invite)
      : undefined;
  const start = useMutation({
    mutationFn: () =>
      apiRequest(base + "suggested-talent/start/", { method: "POST" }),
    retry: false,
    onError: () =>
      setNotice("شروع محاسبه تأیید نشد. وضعیت آگهی را بررسی کنید."),
    onSettled: () => {
      void report.refetch();
    },
  });
  const send = useMutation({
    retry: false,
    mutationFn: ({
      person: p,
      revision,
    }: {
      person: Person;
      revision: string;
    }) =>
      apiRequest<{ state: string }>(base + "invite-candidate/", {
        method: "POST",
        body: JSON.stringify({
          revision,
          candidate_id: p.candidate_id,
          sourced_id: p.sourced_id,
        }),
      }),
    onSuccess: (r) =>
      setNotice(
        r?.state === "queued"
          ? "دعوت در صف ارسال قرار گرفت."
          : labels[r?.state] || "وضعیت دعوت را در سابقه بررسی کنید.",
      ),
    onError: (e) =>
      setNotice(
        (e as { status?: number }).status === 409
          ? "دعوت تکراری است یا شرایط پیشنهاد تغییر کرده است. وضعیت تازه را بررسی کنید."
          : "ثبت دعوت تأیید نشد. ابتدا سابقه و مجوز تماس را بررسی کنید.",
      ),
    onSettled: async () => {
      choose(undefined);
      await report.refetch();
      sending.current = false;
    },
  });
  if (!jobId) return <p>ابتدا یک آگهی فعال انتخاب کنید.</p>;
  return (
    <section className="job-match" aria-label="تطبیق استعدادها">
      <div className="match-heading">
        <div>
          <h2>
            پیشنهادها از آرشیو استعدادها{" "}
            {data?.status === "ready" && (
              <span>({items.length.toLocaleString("fa-IR")})</span>
            )}
          </h2>
          <p>
            امتیاز، میزان تطبیق با معیارهای آگهی را نشان می‌دهد و احتمال استخدام
            نیست.
          </p>
        </div>
        <div className="match-commands">
          {!!data?.invitations.length && (
            <Button
              onClick={() => {
                history.current?.focus();
                history.current?.scrollIntoView({ block: "start" });
              }}
            >
              <History size={16} aria-hidden />
              سابقه دعوت‌ها
            </Button>
          )}
          <Button
            disabled={report.isFetching || send.isPending}
            onClick={() => void report.refetch()}
          >
            <RefreshCw size={16} aria-hidden />
            به‌روزرسانی
          </Button>
        </div>
      </div>
      {notice && (
        <p className="job-notice" role="status">
          {notice}
        </p>
      )}
      {report.isError ? (
        <Problem retry={() => void report.refetch()}>
          دریافت پیشنهادها ممکن نشد. فعال بودن آگهی و دسترسی را بررسی کنید.
        </Problem>
      ) : !data ? (
        <Loading />
      ) : (
        <>
          {data.status !== "ready" ? (
            <div className="job-pending" role="status">
              {labels[data.status] || "وضعیت نامشخص"}
              {data.status === "not_started" ? (
                <Button
                  disabled={start.isPending}
                  onClick={() => start.mutate()}
                >
                  شروع تطبیق
                </Button>
              ) : (
                <progress aria-label="محاسبه تطبیق" />
              )}
            </div>
          ) : !items.length ? (
            <EmptyState
              icon={UsersRound}
              title="در حال حاضر کارجوی واجد شرایطی پیدا نشد."
            >
              <p>
                فقط پروفایل‌های دارای مجوز تطبیق و بدون درخواست قبلی این آگهی
                بررسی می‌شوند.
              </p>
            </EmptyState>
          ) : null}
          <div className="match-list">
            {items.map((p) => (
              <article
                key={keyOf(p)}
                aria-label={
                  "رتبه " + p.rank.toLocaleString("fa-IR") + "، " + p.name
                }
              >
                <div className="match-rank" aria-hidden>
                  {p.rank.toLocaleString("fa-IR")}
                </div>
                <div className="match-body">
                  <h3>
                    <bdi>{p.name}</bdi>
                  </h3>
                  <small className="match-origin">
                    {p.membership?.name ||
                      (p.sourced_id ? "جذب مستقیم" : "استخر استعداد")}
                  </small>
                  <div className="job-skills">
                    {!!p.evidence.matched_skills.length && <small>مشترک</small>}
                    {p.evidence.matched_skills.map((skill) => (
                      <bdi key={skill}>{skill}</bdi>
                    ))}
                  </div>
                  {p.transferable_skills?.map((t) => (
                    <p key={t.source + t.target} className="job-transfer">
                      قابل انتقال از <bdi>{t.source}</bdi> به{" "}
                      <bdi>{t.target}</bdi>
                    </p>
                  ))}
                  <details>
                    <summary>دلایل تطبیق و شواهد{p.evidence.missing_skills?.length ? " · "+p.evidence.missing_skills.length.toLocaleString("fa")+" مهارت بدون شاهد مستقیم":""}</summary>
                    <ul>
                      {p.evidence.reasons.map((r) => (
                        <li key={r}>{r}</li>
                      ))}
                    </ul>
                    {!!p.evidence.semantic_bonus && (
                      <p>
                        امتیاز مهارت‌های نزدیک{" "}
                        {p.evidence.semantic_bonus.toLocaleString("fa-IR")}
                      </p>
                    )}
                    {!!p.evidence.missing_skills?.length && (
                      <p className="match-gap">
                        بدون شاهد مستقیم برای{" "}
                        {p.evidence.missing_skills.join("، ")}
                      </p>
                    )}
                  </details>
                </div>
                <strong className="match-score" aria-label={"امتیاز تطبیق "+p.score.toLocaleString("fa-IR")+" از ۱۰۰"}>
                  {p.score.toLocaleString("fa-IR")} <small>از ۱۰۰</small>
                </strong>
                <div className="match-actions">
                  {p.membership && (
                    <Button
                      aria-label="پرونده کارجو"
                      onClick={() => open(keyOf(p))}
                    >
                      <ContactRound size={16} aria-hidden />
                      پرونده کارجو
                    </Button>
                  )}
                  {p.can_invite && (
                    <Button
                      primary
                      disabled={send.isPending || report.isFetching}
                      onClick={() => {
                        choose({ id: keyOf(p), revision: data.revision });
                        setNotice("");
                      }}
                    >
                      <Send size={15} aria-hidden />
                      دعوت به همکاری
                    </Button>
                  )}
                  {p.invitation ? (
                    <small>
                      {labels[p.invitation.state] || "وضعیت نامشخص"}
                    </small>
                  ) : (
                    !p.can_invite && (
                      <small>مجوز یا نشانی معتبر برای دعوت موجود نیست.</small>
                    )
                  )}
                </div>
              </article>
            ))}
          </div>
          {!!data.invitations.length && (
            <section
              tabIndex={-1}
              aria-label="سابقه دعوت‌ها"
              ref={history}
              className="job-history"
            >
              <h3>
                <History size={17} aria-hidden />
                آخرین دعوت‌های این آگهی
              </h3>
              {data.invitations.map((i) => (
                <div key={i.id}>
                  <bdi>
                    {items.find(
                      (p) => keyOf(p) === (i.candidate_id || i.sourced_id),
                    )?.name || "دعوت " + i.id.slice(0, 8)}
                  </bdi>
                  <span>{labels[i.state] || "وضعیت نامشخص"}</span>
                  <time dateTime={i.created_at}>{date(i.created_at)}</time>
                </div>
              ))}
            </section>
          )}
        </>
      )}
      {choice && (
        <Dialog
          title="دعوت به همکاری"
          busy={send.isPending}
          onClose={() => choose(undefined)}
        >
          {selected ? (
            <>
              <p>
                برای <strong>{selected.name}</strong> دعوت شخصی با اعتبار ۷۲
                ساعت ثبت شود؟
              </p>
              <p className="job-hint">
                درخواست استخدام فقط پس از پذیرش کارجو ثبت می‌شود.
              </p>
              <div className="job-buttons">
                <Button
                  primary
                  disabled={send.isPending}
                  onClick={() => {
                    if (!sending.current) {
                      sending.current = true;
                      send.mutate({
                        person: selected,
                        revision: choice.revision,
                      });
                    }
                  }}
                >
                  تأیید ارسال دعوت
                </Button>
                <Button
                  disabled={send.isPending}
                  onClick={() => choose(undefined)}
                >
                  انصراف
                </Button>
              </div>
            </>
          ) : (
            <p role="alert">
              این پیشنهاد دیگر معتبر نیست. فهرست را به‌روز کنید.
            </p>
          )}
        </Dialog>
      )}
      {membership && (
        <Suspense fallback={<Loading />}>
          <Drawer
            key={membership.id}
            scope={scope}
            pool={{ id: membership.pool_id, name: membership.name }}
            member={{ id: membership.id }}
            close={() => open(undefined)}
          />
        </Suspense>
      )}
    </section>
  );
}
