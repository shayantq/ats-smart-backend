import { apiRequest } from "./apiClient";

export const base = "/sourcing/import/linkedin/";
export const integration = "/integrations/linkedin/";
export type Pool = { id: string; name: string };
export type Connection = { configured: boolean; status: string; refresh_available: boolean; expires_at?: string };
export type Match = {
  target_id: string; target_type: "registered" | "sourced"; fields: string[]; conflicting_fields: string[];
  reasons: string[]; profile?: Record<string, string>;
};
export type Conflict = {
  incoming: { fields: string[]; profile?: Record<string, string | string[]> };
  existing: Match[]; revision: string; blocked: boolean; multiple: boolean;
};
export type ImportJob = {
  job_id: string; pool_id: string; state: string; attempts: number; kind: string; created_at: string;
  error_code?: string; consent_state?: string; conflict?: Conflict; can_cancel?: boolean;
  preview?: { fields: string[]; counts: Record<string, number> };
  merge?: { fields?: string[]; blocked?: boolean };
};
export type ImportPage = { items: ImportJob[]; next: string | null };
export const active = (state: string) => ["queued", "processing", "retrying"].includes(state);
export const methods: Record<string, string> = { json: "داده ساختاریافته", pdf: "فایل پی‌دی‌اف", api: "حساب متصل" };
export const states: Record<string, string> = {
  queued: "در صف", processing: "در حال استخراج", retrying: "در انتظار تلاش مجدد",
  failed: "ناموفق", completed: "استخراج تکمیل شد", conflict: "نیازمند بررسی", merged: "ادغام شد", erased: "حذف شد",
};
export async function pools(all = false) {
  const items: Pool[] = [];
  let cursor: string | null = null;
  do {
    const params = new URLSearchParams({ status: all ? "all" : "active" });
    if (cursor) params.set("cursor", cursor);
    const page: { items: Pool[]; next_cursor: string | null } = await apiRequest("/talent-pools/?" + params);
    items.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor);
  return items;
}

export function importJob(path: string, method = "GET", body?: BodyInit, signal?:AbortSignal, uploadProgress?:(percent:number)=>void) {
  return apiRequest<ImportJob>(base + path, { method, body, signal, uploadProgress, allowImportConflict: true });
}

export function submit(pool: string, kind: string, input: File | string | null, signal?:AbortSignal, uploadProgress?:(percent:number)=>void) {
  if (kind === "api") return importJob("from-api/?pool_id=" + pool, "POST");
  if (kind === "pdf" && input instanceof File) {
    if (input.size > 5 * 1024 * 1024) throw Error("حجم فایل باید حداکثر پنج مگابایت باشد.");
    const form = new FormData();
    form.set("file", input);
    form.set("pool_id", pool);
    return importJob("", "POST", form,signal,uploadProgress);
  }
  if (kind === "json" && typeof input === "string") {
    try {
      const profile = JSON.parse(input);
      if (!profile || Array.isArray(profile) || typeof profile !== "object") throw Error();
    } catch { throw Error("ساختار داده معتبر نیست. یک شیء شامل فیلدهای پروفایل وارد کنید."); }
    // Preserve duplicate keys so the server can reject ambiguous input.
    return importJob("", "POST", '{"pool_id":' + JSON.stringify(pool) + ',"profile":' + input + '}');
  }
  throw Error("ابتدا فایل را انتخاب کنید.");
}
