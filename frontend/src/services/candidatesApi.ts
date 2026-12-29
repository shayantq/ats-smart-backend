/**
 * فراخوانی اندپوینت‌های بک‌اند مربوط به پورتال کارجو:
 * - GET/PUT /api/v1/candidates/me                          پروفایل شخصی
 * - DELETE  /api/v1/candidates/me/                         حذف حساب (ناشناس‌سازی اطلاعات هویتی)
 * - GET     /api/v1/candidates/me/applications                رهگیر وضعیت
 * - GET     /api/v1/candidates/me/offers                       صندوق ورودی پیشنهادها
 * - PUT     /api/v1/candidates/me/applications/{id}/respond     پاسخ به یک پیشنهاد
 * - POST    /api/v1/resumes/upload                                آپلود رزومه
 */

import { apiRequest, apiUploadFile, fetchAllCursorPages } from "./apiClient";
import type {
  ApplicationTrackerItem,
  CandidateProfile,
  CandidateProfileUpdatePayload,
  OfferDecision,
  OfferInboxItem,
  OfferResponseResult,
  ResumeUploadResult,
} from "../types/candidate";

export async function fetchMyProfile(): Promise<CandidateProfile> {
  return apiRequest<CandidateProfile>("/candidates/me");
}

export async function updateMyProfile(payload: CandidateProfileUpdatePayload): Promise<CandidateProfile> {
  return apiRequest<CandidateProfile>("/candidates/me", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export interface AccountDeletionResult {
  message: string;
  resumes_cleared: number;
  files_deleted: number;
}

export async function deleteMyAccount(): Promise<AccountDeletionResult> {
  return apiRequest<AccountDeletionResult>("/candidates/me/", { method: "DELETE" });
}

export async function fetchMyApplications(): Promise<ApplicationTrackerItem[]> {
  return fetchAllCursorPages<ApplicationTrackerItem>("/candidates/me/applications");
}

export async function fetchMyOffers(): Promise<OfferInboxItem[]> {
  return fetchAllCursorPages<OfferInboxItem>("/candidates/me/offers");
}

export async function respondToOffer(
  applicationId: string,
  decision: OfferDecision,
): Promise<OfferResponseResult> {
  return apiRequest<OfferResponseResult>(`/candidates/me/applications/${applicationId}/respond`, {
    method: "PUT",
    body: JSON.stringify({ decision }),
  });
}

export interface UploadResumePayload {
  referralCode?: string;
  jobId: string;
  file: File;
}

export async function uploadResume({ jobId, file,referralCode }: UploadResumePayload): Promise<ResumeUploadResult> {
  const formData = new FormData();
  formData.append("job_id", jobId);
  formData.append("file", file);
  if(referralCode)formData.append("referral_code",referralCode);
  return apiUploadFile<ResumeUploadResult>("/resumes/upload", formData);
}
