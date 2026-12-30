import { CalendarDays, VideoOff, LockKeyhole } from "lucide-react";
import { EmptyState, Loading, Problem } from "../WorkspaceUI";
import { useQuery } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../../services/apiClient";

interface Invitation {
  interview_id: string;
  scheduled_at: string | null;
  job_title: string;
  room_link: string;
  media_status: string;
}

export default function InterviewsTab() {
  const query = useQuery({
    queryKey: ["my-interview-rooms"],
    retry: false,
    queryFn: () => apiRequest<Invitation[]>("/interview-rooms/"),
  });
  if (query.isPending) return <Loading />;
  if (query.isError) {
    const status = query.error instanceof ApiError ? query.error.status : null;
    if (status === 403)
      return (
        <EmptyState
          icon={LockKeyhole}
          title="دسترسی به مصاحبه‌های تصویری ندارید."
        >
          <p>برای بررسی دسترسی با مسئول استخدام تماس بگیرید.</p>
        </EmptyState>
      );
    if (status === 503)
      return (
        <EmptyState
          icon={VideoOff}
          title="سرویس مصاحبه تصویری فعلاً در دسترس نیست."
        >
          <p>برای مشاهدهٔ دعوت‌ها، کمی بعد دوباره بررسی کنید.</p>
          <button className="ui-button" onClick={() => void query.refetch()}>
            بررسی دوباره
          </button>
        </EmptyState>
      );
    return (
      <Problem retry={() => void query.refetch()}>
        دریافت فهرست مصاحبه‌ها انجام نشد.
      </Problem>
    );
  }
  if (!query.data.length)
    return (
      <EmptyState
        icon={CalendarDays}
        title="هنوز دعوت به مصاحبه‌ای ثبت نشده است."
      >
        <button className="ui-button" onClick={() => void query.refetch()}>
          بررسی دوباره
        </button>
      </EmptyState>
    );
  return (
    <ul className="divide-y divide-slate-400">
      {query.data.map((item) => (
        <li
          key={item.interview_id}
          className="flex flex-wrap items-center justify-between gap-3 py-4"
        >
          <div>
            <h2 className="font-bold">{item.job_title}</h2>
            {item.scheduled_at && (
              <time dateTime={item.scheduled_at}>
                {new Date(item.scheduled_at).toLocaleString("fa-IR")}
              </time>
            )}
          </div>
          {!["ended", "recorded", "incomplete"].includes(item.media_status) && (
            <a
              className="rounded border border-slate-400 px-4 py-2"
              href={item.room_link}
            >
              ورود به مصاحبه
            </a>
          )}
        </li>
      ))}
    </ul>
  );
}
