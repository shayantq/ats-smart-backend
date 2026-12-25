/**
 * فراخوانی اندپوینت‌های بک‌اند مربوط به سرویس مصاحبه‌ها:
 * - GET /api/v1/interviews/?date=&status=&application_id=   لیست مصاحبه‌ها (فیلترپذیر)
 * - PUT /api/v1/interviews/{id}/evaluation                    ثبت ارزیابی و نمرات
 */

import { apiRequest } from "./apiClient";
import type { AudioAnalysis, Interview, InterviewEvaluationPayload, InterviewListResponse, InterviewStatus } from "../types/interview";

export interface FetchInterviewsParams {
  date?: string; // فرمت YYYY-MM-DD
  status?: InterviewStatus;
  applicationId?: string;
  recorded?: boolean;
}

function interviewFilters(params: FetchInterviewsParams): Record<string, string> {
  const queryParams: Record<string, string> = {};
  if (params.date) queryParams.date = params.date;
  if (params.status) queryParams.status = params.status;
  if (params.applicationId) queryParams.application_id = params.applicationId;
  if (params.recorded) queryParams.recorded = "true";
  return queryParams;
}

export function fetchInterviewPage(
  params: FetchInterviewsParams,
  cursor: string | null,
  direction: "next" | "prev",
  signal?: AbortSignal,
): Promise<InterviewListResponse> {
  const search = new URLSearchParams({ ...interviewFilters(params), limit: "12", direction });
  if (cursor) search.set("cursor", cursor);
  return apiRequest<InterviewListResponse>(`/interviews/?${search}`, { signal });
}

export function fetchInterviewAudioAnalysis(interviewId: string, signal?: AbortSignal): Promise<AudioAnalysis> {
  return apiRequest<AudioAnalysis>(`/interviews/${encodeURIComponent(interviewId)}/audio-analysis`, {
    cache: "no-store",
    signal,
  });
}

export function fetchInterviewAnalytics(interviewId: string, signal?: AbortSignal) {
  return apiRequest<import("../types/interview").InterviewAnalyticsReport>(`/interviews/${encodeURIComponent(interviewId)}/analytics/`, {
    cache: "no-store", signal,
  });
}

export async function submitInterviewEvaluation(
  interviewId: string,
  payload: InterviewEvaluationPayload,
): Promise<Interview> {
  return apiRequest<Interview>(`/interviews/${interviewId}/evaluation`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}
