import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";
import type { Interview } from "../../types/interview";

export default function ScheduleInterview({ applicationId }: { applicationId: string }) {
  const [open, setOpen] = useState(false);
  const [interviewerId, setInterviewerId] = useState("");
  const [date, setDate] = useState("");
  const client = useQueryClient();
  const staff = useQuery({
    queryKey: ["interviewers"], enabled: open, retry: false,
    queryFn: () => apiRequest<{ id: string; email: string }[]>("/interview-rooms/interviewers"),
  });
  const create = useMutation({
    mutationFn: () => apiRequest<Interview>("/interviews/", { method: "POST", body: JSON.stringify({
      application_id: applicationId, interviewer_id: interviewerId, scheduled_at: new Date(date).toISOString(),
    }) }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["interviews"] }),
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    if (interviewerId && date && Number.isFinite(Date.parse(date))) create.mutate();
  }
  return <section className="my-4 border-y border-rule py-3">
    <button className="rounded border border-rule px-3 py-2 text-sm" aria-expanded={open} onClick={() => setOpen(value => !value)}>زمان‌بندی مصاحبه تصویری</button>
    {open && <form className="mt-3 space-y-3" onSubmit={submit}>
      {staff.isError && <p role="alert">سرویس مصاحبه تصویری در دسترس نیست.</p>}
      <label className="block text-sm">مصاحبه‌کننده
        <select className="mt-1 block w-full rounded border border-rule bg-paper p-2" required value={interviewerId} onChange={event => setInterviewerId(event.target.value)}>
          <option value="">انتخاب کنید</option>{staff.data?.map(person => <option key={person.id} value={person.id}>{person.email}</option>)}
        </select>
      </label>
      <label className="block text-sm">زمان جلسه<input type="datetime-local" required value={date} onChange={event => setDate(event.target.value)} className="mt-1 block w-full rounded border border-rule bg-paper p-2" /></label>
      <button type="submit" disabled={staff.isPending || staff.isError || create.isPending || !interviewerId || !date} className="rounded border border-rule px-3 py-2 text-sm disabled:opacity-50">ساخت لینک مصاحبه</button>
      {create.isError && <p role="alert">ثبت مصاحبه انجام نشد.</p>}
      {create.data?.room_link && <p role="status">مصاحبه ثبت شد. <a className="underline" href={create.data.room_link}>مشاهده اتاق مصاحبه</a></p>}
    </form>}
  </section>;
}
