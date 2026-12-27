import { useState } from "react";
import type { Conflict, Match } from "../../services/sourcingApi";

export const labels: Record<string, string> = {
  name: "نام کامل", first_name: "نام", last_name: "نام خانوادگی", headline: "عنوان حرفه‌ای",
  email: "ایمیل", phone: "تلفن", skills: "مهارت‌ها", experience: "سابقه کار", education: "تحصیلات",
  linkedin_url: "نشانی لینکدین",
};

type Props = { conflict: Conflict; busy: boolean; confirm: (data: object) => void };

function Compare({ target, conflict, busy, confirm }: Props & { target: Match }) {
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [checked, setChecked] = useState(false);
  const others = conflict.existing.filter(item => item !== target).flatMap(item => item.reasons);
  const fields = Array.from(new Set([...conflict.incoming.fields, ...target.fields]));
  const required = [...target.conflicting_fields, ...others];
  return <div className="space-y-4">
    <p className="text-sm text-muted">تا دریافت رضایت، اطلاعات خصوصی ذخیره‌شده نمایش داده نمی‌شود. اگر هویت شخص روشن نیست، ادغام نکنید.</p>
    <div className="overflow-auto">
      <table className="w-full text-right text-sm">
        <thead><tr>{["فیلد", "پرونده فعلی", "ورودی", "انتخاب شما"].map(title =>
          <th className="p-2" key={title}>{title}</th>)}</tr></thead>
        <tbody>{fields.map(field => {
          const incoming = conflict.incoming.profile?.[field === "name" ? "full_name" : field];
          const restricted = others.includes(field);
          return <tr className="border-t border-rule" key={field}>
            <th scope="row" className="p-2">{labels[field]}</th>
            <td className="p-2">{target.profile?.[field] || (target.fields.includes(field) ? "موجود" : "—")}</td>
            <td className="p-2">{(Array.isArray(incoming) ? incoming.join("، ") : incoming) ||
              (conflict.incoming.fields.includes(field) ? "موجود" : "—")}</td>
            <td className="p-2">{required.includes(field) ?
              <select aria-label={labels[field]} className="candidate-field min-w-36" value={choices[field] || ""}
                onChange={event => { setChecked(false); setChoices({ ...choices, [field]: event.target.value }); }}>
                <option value="">انتخاب کنید</option>
                <option value="existing">{restricted ? "رد شناسه مشترک" : "حفظ فعلی"}</option>
                {!restricted && <option value="incoming">ورودی جدید</option>}
                {["education", "experience", "skills"].includes(field) && <option value="union">ترکیب فهرست‌ها</option>}
              </select> : target.fields.includes(field) ? "حفظ فعلی" : "افزودن"}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={checked}
      onChange={e => setChecked(e.target.checked)} />هویت مشترک و انتخاب فیلدها را تأیید می‌کنم. رضایت و حساب کاربری منتقل نمی‌شوند.</label>
    <button className="source-action" disabled={busy || !checked || required.some(k => !choices[k])}
      onClick={() => confirm({ target_id: target.target_id, target_type: target.target_type,
        revision: conflict.revision, choices, confirm: checked })}>تأیید و ادغام</button>
  </div>;
}

export default function ConflictReview(props: Props) {
  const { conflict } = props;
  const [chosen, setChosen] = useState("");
  const match = conflict.existing.find(x => x.target_type + x.target_id === chosen);
  return <section className="space-y-4">
    <h3 className="font-bold">بررسی شباهت پروفایل‌ها</h3>
    {conflict.blocked ? <p role="alert">پرونده معتبر برای ادغام در دسترس نیست.</p> : <>
      {conflict.multiple && <p>چند پرونده پیدا شد. شناسه‌های متعلق به سایر پرونده‌ها قابل انتقال نیستند.</p>}
      <fieldset className="space-y-2"><legend>پرونده مقصد را انتخاب کنید</legend>
        {conflict.existing.map(item => {
          const key = item.target_type + item.target_id;
          return <label key={key} className="flex flex-wrap items-center gap-2 rounded-lg border border-rule p-3">
            <input type="radio" name="destination" checked={key === chosen} onChange={() => setChosen(key)} />
            {item.profile ? [item.profile.first_name, item.profile.last_name].join(" ") : "پروفایل واردشده"}
            <bdi>{item.target_id.slice(0, 8)}</bdi>
            <span className="text-muted">تطابق در {item.reasons.map(k => labels[k]).join("، ")}</span>
          </label>;
        })}
      </fieldset>
      {match && <Compare {...props} key={chosen} target={match} />}
    </>}
  </section>;
}
