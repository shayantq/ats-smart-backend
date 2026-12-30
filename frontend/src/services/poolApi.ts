import { apiRequest } from "./apiClient";

export type Pool = {
  id: string;
  name: string;
  description: string | null;
  member_count: number;
};
export type Member = {
  id: string;
  candidate_id: string | null;
  application_id: string | null;
  name: string | null;
  job: string | null;
  source: string;
  score: number | null;
  consent_state: string;
  consent_expires_at: string | null;
  added_at: string;
  tags: string[];
};
export type Filters = {
  search: string;
  sort: string;
  consent: string;
  source?: string;
  tag?: string;
  job?: string;
  minimum?: number;
  maximum?: number;
};
type Page<T> = { items: T[]; next_cursor: string | null };
export const root = "/talent-pools/";
export async function collect<T>(path: string, signal: AbortSignal) {
  let cursor: string | null = null;
  const items: T[] = [];
  do {
    const page: Page<T> = await apiRequest(
      path +
        "?limit=100" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
      { signal },
    );
    items.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor);
  return items;
}
export function directory(
  id: string,
  filters: Filters,
  applicants: boolean,
  cursor: string | null,
  signal: AbortSignal,
) {
  return apiRequest<Page<Member>>(root + id + "/directory/", {
    method: "POST",
    body: JSON.stringify({ ...filters, cursor, applicants }),
    signal,
  });
}
export function savePool(
  id: string | undefined,
  name: string,
  description: string,
) {
  return apiRequest<Pool>(root + (id ? id + "/" : ""), {
    method: id ? "PATCH" : "POST",
    body: JSON.stringify({ name, description: description.trim() || null }),
  });
}
export type Action = "add" | "move" | "remove";
export function bulk(
  id: string,
  operation: Action,
  rows: Member[],
  destination?: string,
) {
  const data =
    operation === "add"
      ? {
          operation,
          members: rows.map(({ candidate_id, application_id }) => ({
            candidate_id,
            application_id,
          })),
        }
      : {
          operation,
          candidate_ids: rows.map((m) => m.candidate_id),
          membership_ids: rows.map((m) => m.id),
          destination_pool_id: operation === "move" ? destination : undefined,
        };
  return apiRequest<{ affected: number }>(root + id + "/members/bulk/", {
    method: "POST",
    body: JSON.stringify(data),
  });
}
