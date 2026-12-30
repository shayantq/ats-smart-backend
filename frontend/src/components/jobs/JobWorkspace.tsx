import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  BriefcaseBusiness,
  Columns3,
  Sparkles,
  FileText,
  MapPin,
} from "lucide-react";
import { apiRequest } from "../../services/apiClient";
import { STATUS_COLUMNS } from "../../types/application";
import type { Job } from "../../types/job";
import "./jobs.css";

export default function JobWorkspace({
  job,
  view,
}: {
  job: Job;
  view: string;
}) {
  const id = job.job_id;
  const { data, error } = useQuery({
    queryKey: ["application-counts", id],
    queryFn: ({ signal }) =>
      apiRequest<Record<string, number>>(
        "/applications/counts?job_id=" + encodeURIComponent(id),
        { signal },
      ),
    staleTime: 15000,
  });
  const count = (keys: string[]) =>
    !data || error || keys.some((k) => !Number.isFinite(data[k]))
      ? "—"
      : keys.reduce((sum, key) => sum + data[key], 0).toLocaleString("fa-IR");
  const stages = STATUS_COLUMNS.map((x) => x.value).filter(
    (x) => x !== "Draft",
  );
  return (
    <section className="job-home" aria-label="فضای آگهی">
      <div className="job-intro">
        <div>
          <h2>
            <bdi>{job.title}</bdi>
          </h2>
          <div>
            {job.department && (
              <span>
                <BriefcaseBusiness size={15} aria-hidden />
                {job.department}
              </span>
            )}
            {job.location && (
              <span>
                <MapPin size={15} aria-hidden />
                {job.location}
              </span>
            )}
            {job.created_at && (
              <time dateTime={job.created_at}>
                انتشار {new Date(job.created_at).toLocaleDateString("fa-IR")}
              </time>
            )}
          </div>
        </div>
        <dl>
          {[
            ["درخواست ثبت‌شده", count(stages)],
            [
              "در فرایند",
              count(stages.filter((x) => x !== "Hired" && x !== "Rejected")),
            ],
            ["استخدام", count(["Hired"])],
            ["رد شده", count(["Rejected"])],
          ].map(([label, n]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{n}</dd>
            </div>
          ))}
        </dl>
      </div>
      {error && <p role="alert">آمار درخواست‌ها دریافت نشد.</p>}
      <details>
        <summary>
          <FileText size={16} aria-hidden />
          جزئیات آگهی
        </summary>
        <p>{job.description || "شرحی برای این آگهی ثبت نشده است."}</p>
        <div className="job-skills">
          {job.skills_required?.map((s) => <bdi key={s}>{s}</bdi>)}
        </div>
        {job.salary_range && (
          <p>
            بازهٔ حقوق <bdi>{job.salary_range}</bdi>
          </p>
        )}
      </details>
      <nav aria-label="بخش‌های آگهی">
        {(
          [
            ["/jobs", "مراحل استخدام", Columns3],
            ["/jobs/suggestions", "استعدادهای پیشنهادی", Sparkles],
          ] as const
        ).map(([path, label, Icon]) => (
          <Link
            aria-current={path === view ? "page" : undefined}
            key={path}
            to={path + "?job=" + id}
          >
            <Icon size={17} aria-hidden />
            {label}
          </Link>
        ))}
      </nav>
    </section>
  );
}
