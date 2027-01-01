import { apiRequest, ApiError } from "./apiClient";

export type Opening = {
  job_id: string;
  tenant_id: string;
  title: string;
  company: string;
  department?: string;
  description?: string;
  skills: string[];
  valid_until?: string;
};
type Hint = {
  job: string;
  tenant: string;
  code: string;
  until: number;
  visit: string;
};
type Pending = { job: string; code: string; visit: string; until: number };
type Store = { active?: string; entries: Hint[]; pending?: Pending };
const key = "ats.referral.v3";
const uuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;
export const validCode = (v: unknown): v is string =>
  typeof v === "string" && /^[\w-]{22}$/.test(v);
const ttl = 72 * 3600000;
let memory: Store = { entries: [] };
let volatile = false;
function valid(x: Pending) {
  return (
    x &&
    typeof x.job === "string" &&
    (!x.job || uuid.test(x.job)) &&
    validCode(x.code) &&
    typeof x.visit === "string" &&
    uuid.test(x.visit) &&
    Number.isFinite(x.until) &&
    x.until > Date.now() &&
    x.until <= Date.now() + ttl
  );
}
function save(s: Store) {
  memory = s;
  try {
    if (!volatile) {
      if (!s.active && !s.entries.length && !s.pending)
        sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, JSON.stringify(s));
    }
  } catch {
    volatile = true;
  }
}
function read(): Store {
  let s = memory;
  if (!volatile) {
    try {
      const raw = sessionStorage.getItem(key);
      s = raw ? JSON.parse(raw) : { entries: [] };
    } catch (e) {
      if (e instanceof SyntaxError) {
        save({ entries: [] });
        return memory;
      }
      volatile = true;
    }
  }
  const entries = Array.isArray(s?.entries)
    ? s.entries.filter(
        (h) =>
          valid(h) &&
          !!h.job &&
          typeof h.tenant === "string" &&
          uuid.test(h.tenant),
      )
    : [];
  const active =
    typeof s?.active === "string" && uuid.test(s.active) ? s.active : undefined;
  const pending = s?.pending && valid(s.pending) ? s.pending : undefined;
  const state = { active, entries, pending };
  if (entries.length !== s?.entries?.length || (!pending && s?.pending))
    save(state);
  return state;
}
export function referralHint(job?: string) {
  const s = read();
  return s.entries.find((h) => h.job === (job ?? s.active));
}
export function activeJob() {
  return read().active;
}
export function memoryOnly() {
  return volatile;
}
export function forgetReferral(job?: string, code?: string) {
  if (!job) {
    save({ entries: [] });
    return;
  }
  const s = read();
  if (code && s.entries.some((h) => h.job === job && h.code !== code)) return;
  s.entries = s.entries.filter((h) => h.job !== job);
  if (s.active === job) s.active = undefined;
  if (s.pending?.job === job) s.pending = undefined;
  save(s);
}
export function chooseJob(job?: string) {
  const s = read();
  s.active = job || undefined;
  s.pending = undefined;
  save(s);
}
export function postPublic<T>(path: string, body: unknown) {
  return apiRequest<T>("/referrals/" + path + "/", {
    auth: false,
    method: "POST",
    body: JSON.stringify(body),
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
}
export type Entry = { job: string; pending?: Pending; invalid?: boolean };
export function publicEntry(url: URL): Entry | undefined {
  const path = url.pathname.match(/^\/jobs\/([^/]+)\/?$/);
  const job = path?.[1].toLowerCase() ?? "";
  const query = url.searchParams.getAll("ref");
  const legacy = url.hash.startsWith("#ref=");
  if (url.pathname !== "/" && !uuid.test(job)) return;
  if (!query.length && !legacy && !job && !url.searchParams.has("referral"))
    return;
  if (legacy) {
    query.push(url.hash.slice(5));
    url.hash = "";
  }
  url.searchParams.delete("ref");
  const s = read();
  let pending: Pending | undefined;
  const invalid =
    query.length > 0 && (query.length !== 1 || !validCode(query[0]));
  if (query.length === 1 && !invalid) {
    const code = query[0];
    const previous = s.entries.find(
      (h) => h.code === code && (!job || h.job === job),
    );
    pending = {
      job,
      code,
      visit:
        previous?.visit ??
        (s.pending?.code === code ? s.pending.visit : crypto.randomUUID()),
      until: previous?.until ?? Date.now() + ttl,
    };
  } else if (!query.length && s.pending?.job === job) pending = s.pending;
  if (!job) url.searchParams.set("referral", "open");
  history.replaceState(history.state, "", url.pathname + url.search + url.hash);
  save({ ...s, pending });
  return { job, pending, invalid };
}
export const definitive = (e: unknown) =>
  e instanceof ApiError && [400, 404, 410, 422].includes(e.status);
export async function checkedHint(job?: string, manual?: string) {
  const h = referralHint(job);
  const code = manual ?? h?.code;
  const target = job ?? h?.job;
  if (!target || !validCode(code)) return;
  const cached = h?.code === code ? h : undefined;
  try {
    const detail = await postPublic<Opening>("context", {
      code,
      job_id: target,
      tenant_id: cached?.tenant,
      visit_id: cached?.visit,
    });
    if (
      detail.job_id !== target ||
      (cached && detail.tenant_id !== cached.tenant)
    )
      return;
    return {
      code,
      job: target,
      tenant: detail.tenant_id,
      visit: cached?.visit,
      detail,
    };
  } catch (e) {
    if (!definitive(e)) throw e;
    forgetReferral(target, code);
  }
}
function isCurrent(s: Store, p: Pending) {
  return (
    s.pending?.visit === p.visit &&
    s.pending.job === p.job &&
    s.pending.code === p.code
  );
}
export async function openEntry(entry: Entry) {
  const { job, pending } = entry;
  if (pending) {
    try {
      const detail = await postPublic<Opening>("visit", {
        code: pending.code,
        job_id: job || undefined,
        visit_id: pending.visit,
      });
      const until = Math.min(
        pending.until,
        Date.parse(detail.valid_until ?? ""),
      );
      if ((job && detail.job_id !== job) || !(until > Date.now()))
        throw new ApiError("اعتبار معرفی پایان یافته است.", 410);
      const s = read();
      if (!isCurrent(s, pending)) throw new Error("پیوند فعال تغییر کرده است.");
      {
        const hint = {
          ...pending,
          job: detail.job_id,
          tenant: detail.tenant_id,
          until,
        };
        save({
          active: hint.job,
          entries: [hint, ...s.entries.filter((x) => x.job !== hint.job)],
        });
        const clean = new URL(location.href);
        clean.pathname = "/jobs/" + hint.job;
        clean.searchParams.delete("referral");
        history.replaceState(
          history.state,
          "",
          clean.pathname + clean.search + clean.hash,
        );
      }
      return { detail, code: pending.code, invalid: false };
    } catch (e) {
      if (!definitive(e)) throw e;
      const s = read();
      if (isCurrent(s, pending)) save({ ...s, pending: undefined });
      if (job && isCurrent(s, pending)) forgetReferral(job, pending.code);
    }
  } else if (job && !entry.invalid) {
    const had = referralHint(job);
    const valid = await checkedHint(job);
    if (valid) {
      chooseJob(job);
      return { detail: valid.detail, code: valid.code, invalid: false };
    }
    if (had) entry = { job, invalid: true };
  }
  const detail = job
    ? await postPublic<Opening>("public-job", { job_id: job })
    : undefined;
  return {
    detail,
    code: undefined,
    invalid: !!pending || !!entry.invalid || !job,
  };
}
