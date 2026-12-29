import { apiRequest } from "./apiClient";
import type { ApplicationsTrendResponse, RecruitmentFunnelResponse } from "../types/analytics";

export interface SourceRow {
  sourced: number;
  duplicates: number;
  departures: number;
  hired_candidates: number;
  source: string;
  candidates: number;
  applicants: number;
  application_rate: number | null;
  applications: number;
  hires: number;
  hire_rate: number | null;
  submitted: number;
  verified_referrals?: number;
  submitted_hires: number;
  memberships: number;
  pool_candidates: number;
  pool_applications: number;
  pool_hires: number;
  imports: number;
  accepted: number;
  merges: number;
  pdf: number;
  json: number;
  api: number;
  failed: number;
  conflicts: number;
}

export type SourceFilters = { job_id?: string; pool_id?: string; start: string; end: string; source: string };
export type Trend = { date: string; applications: number; hires: number; memberships: number; departures: number };
export type Report = { start: string; end: string; items: SourceRow[]; series: Trend[]; bucket: string };
export type Detail = { id: string; name: string; person: string | null; state: string; source: string; ts: string; method?: string };

function sourcePath(filters: SourceFilters) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  return `/analytics/sources?${params}`;
}

export function fetchSources(filters: SourceFilters) {
  return apiRequest<Report>(sourcePath(filters));
}

export function fetchDetails(filters: SourceFilters, metric: string, offset: number) {
  return apiRequest<{ items: Detail[]; next: number | null }>(sourcePath(filters) +
    "&metric=" + encodeURIComponent(metric) + "&offset=" + offset);
}

/** GET /api/v1/analytics/funnel — فقط Admin/HR_Manager (۴۰۳ برای بقیه‌ی نقش‌ها) */
export async function fetchRecruitmentFunnel(params: { jobId?: string } = {}): Promise<RecruitmentFunnelResponse> {
  const searchParams = new URLSearchParams();
  if (params.jobId) {
    searchParams.set("job_id", params.jobId);
  }
  const query = searchParams.toString();
  return apiRequest<RecruitmentFunnelResponse>(`/analytics/funnel${query ? `?${query}` : ""}`);
}

/** GET /api/v1/analytics/applications-trend — فقط Admin/HR_Manager (۴۰۳ برای بقیه‌ی نقش‌ها) */
export async function fetchApplicationsTrend(
  params: { days?: number; jobId?: string } = {},
): Promise<ApplicationsTrendResponse> {
  const searchParams = new URLSearchParams();
  searchParams.set("days", String(params.days ?? 30));
  if (params.jobId) {
    searchParams.set("job_id", params.jobId);
  }
  return apiRequest<ApplicationsTrendResponse>(`/analytics/applications-trend?${searchParams.toString()}`);
}
