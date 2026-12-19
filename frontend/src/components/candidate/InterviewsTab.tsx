import { useQuery } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";

interface Invitation { interview_id: string; scheduled_at: string | null; job_title: string; room_link: string; media_status: string }

export default function InterviewsTab() {
  const query = useQuery({ queryKey: ["my-interview-rooms"], queryFn: () => apiRequest<Invitation[]>("/interview-rooms/") });
  if (query.isPending) return <p role="status">در حال دریافت مصاحبه‌ها...</p>;
  if (query.isError) return <div role="alert"><p>مصاحبه تصویری در دسترس نیست یا دریافت فهرست انجام نشد.</p><button onClick={() => void query.refetch()}>تلاش دوباره</button></div>;
  if (!query.data.length) return <p>هنوز دعوت به مصاحبه‌ای ثبت نشده است.</p>;
  return <ul className="divide-y divide-slate-400">{query.data.map(item => <li key={item.interview_id} className="flex flex-wrap items-center justify-between gap-3 py-4">
    <div><h2 className="font-bold">{item.job_title}</h2>{item.scheduled_at && <time dateTime={item.scheduled_at}>{new Date(item.scheduled_at).toLocaleString("fa-IR")}</time>}</div>
    {!["ended", "recorded", "incomplete"].includes(item.media_status) && <a className="rounded border border-slate-400 px-4 py-2" href={item.room_link}>ورود به مصاحبه</a>}
  </li>)}</ul>;
}
