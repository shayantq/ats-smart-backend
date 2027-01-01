/**
 * فراخوانی اندپوینت‌های احراز هویت بک‌اند:
 * - POST /api/v1/auth/login   ورود با ایمیل و رمز عبور → access_token
 * - GET  /api/v1/auth/me      اطلاعات و نقش کاربر لاگین‌شده
 */

import { apiRequest } from "./apiClient";
import { checkedHint } from "./referralHint";
import type { AuthUser } from "../store/slices/authSlice";

interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

interface CurrentUserResponse {
  user_id: string;
  tenant_id?: string | null;
  email: string;
  role: string;
}

export async function login(email: string, password: string): Promise<LoginResponse> {
  return apiRequest<LoginResponse>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
    auth: false,
  });
}

/**
 * ثبت‌نام کارجو — POST /api/v1/auth/register. data_consent (تأیید رضایت‌نامه‌ی پردازش داده‌های شخصی)
 * برای کارجو الزامی است؛ زمان رضایت را سرور ثبت می‌کند.
 */
export async function registerCandidate(email: string, password: string, dataConsent: boolean): Promise<void> {
  const hint=await checkedHint().catch(()=>undefined);
  await apiRequest<unknown>("/auth/register", {
    method: "POST",
    body: JSON.stringify({ email, password, role: "Candidate", data_consent: dataConsent,
      referral_code:hint?.code,referral_job_id:hint?.job,referral_tenant_id:hint?.tenant }),
    auth: false,
  });
}

export async function fetchCurrentUser(): Promise<AuthUser> {
  const me = await apiRequest<CurrentUserResponse>("/auth/me");
  return { id: me.user_id, email: me.email, role: me.role, tenant_id: me.tenant_id };
}
