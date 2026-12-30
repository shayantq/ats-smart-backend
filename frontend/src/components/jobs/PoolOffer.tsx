import { useState, useRef, useEffect } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import { FolderPlus, X } from "lucide-react";
import { Button, Dialog, Problem } from "../WorkspaceUI";
import { apiRequest } from "../../services/apiClient";
import { pools } from "../../services/sourcingApi";
export type Rejection = { id: string; name: string };
type Offer = {
  id: string;
  application_id: string;
  status: string;
  eligibility_reasons: string[];
};
const base = "/talent-recommendations/";
export default function PoolOffer({
  event,
  scope,
  done,
}: {
  event: Rejection;
  scope: string;
  done: (message: string) => void;
}) {
  const cache = useQueryClient();
  const [editing, edit] = useState(false),
    [pool, select] = useState(""),
    [error, fail] = useState("");
  const saving = useRef(false);
  const query = useQuery({
    queryKey: ["rejection-offer", scope, event.id],
    queryFn: ({ signal }) =>
      apiRequest<{ items: Offer[] }>(
        base + "?status=pending&application_id=" + encodeURIComponent(event.id),
        { signal },
      ),
    retry: 1,
    gcTime: 0,
    refetchInterval: 15000,
  });
  const offer = query.data?.items.find(
    (i) => i.application_id === event.id && i.status === "pending",
  );
  const list = useQuery({
    queryKey: ["pools", scope],
    queryFn: () => pools(),
    enabled: editing,
    retry: 1,
  });
  const selected = list.data?.find((p) => p.id === pool);
  const mutation = useMutation({
    retry: false,
    mutationFn: async (action: "dismiss" | "add") => {
      if (!offer || (action === "add" && !selected)) throw Error();
      return apiRequest<Offer>(base + offer.id + "/" + action + "/", {
        method: "POST",
        ...(action === "add"
          ? { body: JSON.stringify({ pool_id: pool }) }
          : {}),
      });
    },
    onSuccess: (result) => {
      if (result.status === "added") {
        for (const key of [
          ["pools", scope],
          ["directory", scope, pool],
          ["campaign-pools", scope],
          ["analytics", "sources"],
        ])
          void cache.invalidateQueries({ queryKey: key });
        done("عضویت ثبت شد. وضعیت رضایت را در استخر بررسی کنید.");
      } else done("پیشنهاد کنار گذاشته شد.");
    },
    onError: async (e) => {
      const updated = await query.refetch();
      if (!updated.isError && !updated.data?.items.length) {
        done("این پیشنهاد دیگر باز نیست. وضعیت استخر را بررسی کنید.");
        return;
      }
      fail(
        (e as { status?: number }).status === 409
          ? "عضویت تکراری یا استخر نامعتبر است. استخر دیگری انتخاب کنید."
          : "ثبت تصمیم تأیید نشد. دوباره وضعیت را بررسی کنید.",
      );
      void list.refetch();
    },
    onSettled: () => {
      saving.current = false;
    },
  });
  function decide(action: "dismiss" | "add") {
    if (saving.current) return;
    saving.current = true;
    fail("");
    mutation.mutate(action);
  }
  useEffect(() => {
    if (query.isSuccess && !offer && !saving.current)
      done(editing ? "پیشنهاد دیگر در دسترس نیست." : "");
  }, [query.isSuccess, offer, editing, done]);
  if (query.isError)
    return (
      <aside className="pool-offer">
        <Problem retry={() => void query.refetch()}>
          بررسی پیشنهاد استخر ناموفق بود.
        </Problem>
        <Button onClick={() => done("")}>بستن</Button>
      </aside>
    );
  if (!offer) return null;
  return (
    <>
      <aside className="pool-offer" aria-label="پیشنهاد استخر استعداد">
        <div role="status">
          <strong>{event.name}</strong>
          <p>
            {offer.eligibility_reasons.includes("above_threshold")
              ? "امتیاز کارجو بالاتر از آستانهٔ سازمان است."
              : "کارجو به مرحلهٔ مصاحبه رسیده است."}
          </p>
        </div>
        <Button
          aria-label="کنار گذاشتن پیشنهاد"
          disabled={mutation.isPending}
          onClick={() => decide("dismiss")}
        >
          <X size={16} aria-hidden />
        </Button>
        {!editing && error && <p role="alert">{error}</p>}
        <Button
          primary
          disabled={mutation.isPending}
          onClick={() => edit(true)}
        >
          <FolderPlus size={17} aria-hidden />
          ذخیره در استخر استعدادها
        </Button>
      </aside>
      {editing && (
        <Dialog
          title="انتخاب استخر استعداد"
          busy={mutation.isPending}
          onClose={() => edit(false)}
        >
          <p>عضویت {event.name} به تأیید رضایت کارجو نیاز دارد.</p>
          {list.isError ? (
            <Problem retry={() => void list.refetch()}>
              دریافت استخرها ممکن نشد.
            </Problem>
          ) : (
            <label className="job-destination">
              استخر مقصد
              <select
                className="candidate-field"
                value={selected?.id || ""}
                disabled={!list.data?.length || mutation.isPending}
                onChange={(e) => {
                  select(e.target.value);
                  fail("");
                }}
              >
                <option value="">
                  {list.isPending
                    ? "در حال دریافت…"
                    : list.data?.length
                      ? "انتخاب کنید"
                      : "ابتدا یک استخر فعال بسازید"}
                </option>
                {list.data?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {error && <p role="alert">{error}</p>}
          <div className="job-buttons">
            <Button
              primary
              disabled={!selected || mutation.isPending || list.isError}
              onClick={() => decide("add")}
            >
              تأیید عضویت
            </Button>
            <Button disabled={mutation.isPending} onClick={() => edit(false)}>
              بازگشت
            </Button>
          </div>
        </Dialog>
      )}
    </>
  );
}
