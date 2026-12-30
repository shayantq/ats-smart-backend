import { useRef, useState } from "react";
import { LockKeyhole, GitMerge, Check, ArrowLeft } from "lucide-react";
import type { Conflict, Match } from "../../services/sourcingApi";
export const labels: Record<string, string> = {
  name: "نام کامل",
  first_name: "نام",
  last_name: "نام خانوادگی",
  headline: "عنوان حرفه‌ای",
  email: "ایمیل",
  phone: "تلفن",
  skills: "مهارت‌ها",
  experience: "سابقه کار",
  education: "تحصیلات",
  linkedin_url: "نشانی لینکدین",
};

type Props = {
  conflict: Conflict;
  busy: boolean;
  confirm: (data: object) => void;
};

const lists = ["skills", "education", "experience"];
const identity = (m: Match) => m.target_type + m.target_id;
function Value({
  value,
  present,
}: {
  value?: string | string[];
  present: boolean;
}) {
  if (!present) return <span className="li-dim">ثبت نشده</span>;
  if (!value || !value.length)
    return (
      <span className="li-dim">
        <LockKeyhole size={13} aria-hidden /> محافظت‌شده
      </span>
    );
  return <bdi>{Array.isArray(value) ? value.join("، ") : value}</bdi>;
}
function Compare({
  target,
  conflict,
  busy,
  confirm,
}: Props & { target: Match }) {
  const preview = useRef<HTMLElement>(null);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [checked, setChecked] = useState(false);
  const blocked = conflict.existing
    .filter((m) => m !== target)
    .flatMap((m) => m.reasons);
  const incoming = conflict.incoming;
  const rows = Array.from(new Set([...incoming.fields, ...target.fields]))
    .map((field) => {
      const old = target.fields.includes(field),
        added = incoming.fields.includes(field);
      const other = blocked.includes(field);
      const needs = other || target.conflicting_fields.includes(field);
      const decision =
        choices[field] ?? (needs ? undefined : old ? "existing" : "incoming");
      return {
        field,
        old,
        added,
        other,
        needs,
        decision,
        before: target.profile?.[field],
        after: incoming.profile?.[field === "name" ? "full_name" : field],
        state: other
          ? "شناسهٔ مشترک"
          : needs
            ? "متفاوت"
            : !old
              ? "جدید"
              : !added
                ? "فقط در پرونده"
                : "یکسان",
      };
    })
    .sort((a, b) => Number(b.needs) - Number(a.needs));
  const remaining = rows.filter((r) => !r.decision).length;
  return (
    <>
      <div className="li-scroll">
      <div className="li-grid-head" aria-hidden>
        <span>مشخصه</span>
        <span>پرونده فعلی</span>
        <span>ورودی لینکدین</span>
        <span>انتخاب شما</span>
      </div>
      {rows.map((r) => (
        <div
          key={r.field}
          role="group"
          aria-label={"مقایسه " + labels[r.field]}
          className="li-row"
          data-needs={r.needs}
        >
          <div>
            <strong>{labels[r.field]}</strong>
            <small>{r.state}</small>
          </div>
          <div>
            <small>پرونده فعلی</small>
            <Value value={r.before} present={r.old} />
          </div>
          <div>
            <small>ورودی لینکدین</small>
            <Value value={r.after} present={r.added} />
          </div>
          {r.needs || !r.old ? (
            <select
              aria-label={labels[r.field]}
              disabled={busy}
              value={r.decision || ""}
              onChange={(e) => {
                setChecked(false);
                setChoices({ ...choices, [r.field]: e.target.value });
              }}
            >
              {r.needs && <option value="">انتخاب کنید</option>}
              <option value="existing">
                {r.other
                  ? "رد شناسه مشترک"
                  : r.old
                    ? "حفظ فعلی"
                    : "افزوده نشود"}
              </option>
              {!r.other && <option value="incoming">ورودی جدید</option>}
              {r.old && !r.other && lists.includes(r.field) && (
                <option value="union">ترکیب فهرست‌ها</option>
              )}
            </select>
          ) : (
            <span className="li-effect">
              <Check size={15} aria-hidden />
              {r.old ? "حفظ فعلی" : "افزودن"}
            </span>
          )}
        </div>
      ))}
      <section
        tabIndex={-1}
        ref={preview}
        aria-label="پیش‌نمایش نتیجه"
        className="li-preview"
      >
        <h3>
          <GitMerge size={18} aria-hidden />
          پیش‌نمایش نتیجه
        </h3>
        <dl>
          {rows.map((r) => (
            <div key={r.field} data-change={r.decision==="union"||r.decision==="incoming"}>
              <dt>{labels[r.field]} {r.decision==="union"?"· ترکیب":r.decision==="incoming"?r.old?"· جایگزینی":"· افزودن":""}</dt>
              <dd>
                {!r.decision ? (
                  "در انتظار انتخاب"
                ) : r.decision === "union" ? (
                  <>
                    ترکیب بدون تکرار{" "}
                    {Array.isArray(r.after) && <bdi> · {Array.isArray(r.before)?[...new Set([...r.before,...r.after])].join("، "):r.after.join("، ")}</bdi>}
                    {!r.before&&<small> · مقادیر فعلی محافظت‌شده‌اند</small>}
                  </>
                ) : r.decision === "existing" && !r.old ? (
                  "افزوده نمی‌شود"
                ) : (
                  <>
                    {r.decision === "existing" ? "فعلی" : "لینکدین"}{" "}
                    <ArrowLeft size={13} aria-hidden />{" "}
                    <Value
                      value={r.decision === "existing" ? r.before : r.after}
                      present
                    />
                  </>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </section>
      </div>
      <div className="li-approval">
        <label>
          <input
            disabled={busy}
            type="checkbox"
            checked={checked}
            onChange={(e) => setChecked(e.target.checked)}
          />
          هویت مشترک و انتخاب فیلدها را تأیید می‌کنم. رضایت و حساب کاربری منتقل
          نمی‌شوند.
        </label>
        <div>
          <button
            className="li-jump"
            onClick={() => {
              preview.current?.focus({ preventScroll: true });
              preview.current?.scrollIntoView({ block: "center" });
            }}
          >
            دیدن نتیجه
          </button>
          <span role="status">
            {remaining
              ? remaining.toLocaleString("fa-IR") + " انتخاب مانده"
              : "آمادهٔ تأیید"}
          </span>
          <button
            className="source-action"
            disabled={busy || !checked || !!remaining}
            onClick={() =>
              confirm({
                target_id: target.target_id,
                target_type: target.target_type,
                revision: conflict.revision,
                choices,
                confirm: checked,
              })
            }
          >
            {busy ? "در حال ثبت…" : "تأیید و ادغام"}
          </button>
        </div>
      </div>
    </>
  );
}
export default function ConflictReview(props: Props) {
  const { conflict } = props;
  const [chosen, setChosen] = useState(
    conflict.existing.length === 1 ? identity(conflict.existing[0]) : "",
  );
  const match = conflict.existing.find((x) => identity(x) === chosen);
  if (conflict.blocked)
    return (
      <p role="alert">
        پرونده معتبر برای ادغام در دسترس نیست. وضعیت ورودی را دوباره بررسی کنید.
      </p>
    );
  return (
    <>
      <fieldset className="li-targets" disabled={props.busy}>
        <legend>پرونده مقصد را انتخاب کنید</legend>
        {conflict.multiple && (
          <p>شناسه‌های متعلق به پرونده‌های دیگر قابل انتقال نیستند.</p>
        )}
        {conflict.existing.map((m) => (
          <label key={identity(m)}>
            <input
              type="radio"
              name="destination"
              checked={identity(m) === chosen}
              onChange={() => setChosen(identity(m))}
            />
            <strong>
              {m.target_type === "registered"
                ? "کارجوی ثبت‌نام‌شده"
                : "پروفایل جذب‌شده"}
            </strong>
            {m.profile && [m.profile.first_name, m.profile.last_name].join(" ")}
            <bdi>{m.target_id.slice(0, 8)}</bdi>
            <span>تطابق در {m.reasons.map((k) => labels[k]).join("، ")}</span>
          </label>
        ))}
      </fieldset>
      <p className="li-hint">
        تا دریافت رضایت، مقادیر خصوصی پنهان می‌مانند. اگر از هویت فرد مطمئن
        نیستید ادغام نکنید.
      </p>
      {match && <Compare {...props} key={chosen} target={match} />}
    </>
  );
}
