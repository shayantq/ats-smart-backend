import { EmptyState } from "../WorkspaceUI";
import { CalendarDays } from "lucide-react";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchInterviewPage, type FetchInterviewsParams } from "../../services/interviewsApi";
import InterviewRow from "./InterviewRow";
import { useAppSelector } from "../../store/hooks";

export default function InterviewList({ filters, emptyMessage, canViewAudio }: {
  filters: FetchInterviewsParams;
  emptyMessage: string;
  canViewAudio: boolean;
}) {
  const [page, setPage] = useState<{ cursor: string | null; direction: "next" | "prev" }>({ cursor: null, direction: "next" });
  const viewer = useAppSelector(state => state.auth.user);
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["interviews", filters, page, viewer?.tenant_id, viewer?.id, viewer?.role],
    queryFn: ({ signal }) => fetchInterviewPage(filters, page.cursor, page.direction, signal),
  });

  if (isLoading) return <p role="status" className="p-4 text-sm text-muted">در حال بارگذاری مصاحبه‌ها…</p>;
  if (isError) return (
    <div role="alert" className="border-s-2 border-red-500 ps-3 text-caption text-red-700 dark:text-red-300">
      دریافت مصاحبه‌ها ممکن نشد. <button type="button" className="underline" onClick={() => void refetch()}>تلاش مجدد</button>
    </div>
  );
  if (!data) return null;

  return (
    <>
      {data.items.length > 0 ? (
        <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-2">
          {data.items.map(interview => <InterviewRow key={interview.interview_id} viewer={viewer} interview={interview} canViewAudio={canViewAudio} />)}
        </div>
      ) : <EmptyState icon={CalendarDays} title={emptyMessage}><button className="ui-button" onClick={()=>void refetch()}>بررسی دوباره</button></EmptyState>}
      {(data.has_previous || data.has_next) && (
        <nav className="mt-3 flex flex-wrap gap-2" aria-label="صفحه‌بندی مصاحبه‌ها">
          {data.has_previous && data.previous_cursor && (
            <button type="button" className="rounded border border-rule px-3 py-1 text-caption hover:bg-wash"
              onClick={() => setPage({ cursor: data.previous_cursor, direction: "prev" })}>صفحهٔ قبل</button>
          )}
          {data.has_next && data.next_cursor && (
            <button type="button" className="rounded border border-rule px-3 py-1 text-caption hover:bg-wash"
              onClick={() => setPage({ cursor: data.next_cursor, direction: "next" })}>صفحهٔ بعد</button>
          )}
        </nav>
      )}
    </>
  );
}
