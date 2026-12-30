/**
 * کلاینت سبک برای صحبت با بک‌اند (بدون وابستگی به axios یا کتابخانه‌ی جانبی).
 * توکن دسترسی کاربر لاگین‌شده را از localStorage می‌خواند (بنگرید tokenStorage.ts).
 */

import { clearToken, getToken, sameSession, setToken } from "./tokenStorage";

/**
 * وقتی سرور یک درخواست احرازشده را با 401 رد کند (توکن منقضی/نامعتبر)، اول یک‌بار با Refresh Token
 * (کوکی HttpOnly) توکن تازه گرفته و درخواست تکرار می‌شود. اگر نوسازی هم 401 بدهد (نشست این دستگاه
 * باطل یا منقضی شده)، توکن پاک و این رویداد روی window پخش می‌شود؛ App.tsx با شنیدنش کاربر را به
 * صفحه‌ی ورود برمی‌گرداند.
 */
export const UNAUTHORIZED_EVENT = "ats:unauthorized";

/** کارجو حسابش را حذف کرد (حق فراموش شدن)؛ App.tsx او را با پیام تأیید به صفحه‌ی ورود می‌برد */
export const ACCOUNT_DELETED_EVENT = "ats:account-deleted";

function forceLogin(): void {
  clearToken();
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";

// چند درخواست هم‌زمانی که با 401 برگشته‌اند فقط یک نوسازی مشترک انجام می‌دهند (Refresh Token
// چرخشی است؛ نوسازی‌های موازی با یک توکن، سرور را به «استفاده‌ی دوباره» مشکوک می‌کند)
let refreshInFlight: Promise<boolean> | null = null;

export function refreshAccessToken(): Promise<boolean> {
  if (!refreshInFlight) {
    const previous = getToken();
    refreshInFlight = (async () => {
      try {
        const response = await fetch(`${API_BASE_URL}/auth/refresh`, { method: "POST", credentials: "include" });
        if (!response.ok) return false;
        const body = (await response.json()) as { access_token: string };
        if (previous !== getToken()) return false;
        setToken(body.access_token);
        return true;
      } catch {
        return false;
      } finally {
        refreshInFlight = null;
      }
    })();
  }
  return refreshInFlight;
}

/** درخواست احرازشده؛ 401 → یک‌بار نوسازی و تکرار؛ نوسازی ناموفق → صفحه‌ی ورود */
async function fetchWithSession(send: () => Promise<Response>, usedAuth: boolean): Promise<Response> {
  const original = getToken();
  const response = await send();
  if (response.status !== 401 || !usedAuth || !sameSession(original, getToken())) {
    return response;
  }
  if (original !== getToken() || await refreshAccessToken()) {
    const refreshed = getToken();
    const retried = await send();
    if (retried.status !== 401 || refreshed !== getToken()) return retried;
  } else if (original !== getToken()) return response;
  forceLogin();
  return response;
}

/** خطای سرور را با کد وضعیت HTTP همراه نگه می‌دارد تا فراخوان بتواند 400 را از بقیه تشخیص دهد */
export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseResponse<T>(response: Response, allowImportConflict = false): Promise<T> {
  if (!response.ok) {
    let detail = `خطای سرور (کد ${response.status})`;
    try {
      const body = await response.json();
      if (allowImportConflict && response.status === 409 && body?.state === "conflict" && body.conflict) return body;
      if (typeof body?.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // بدنه‌ی پاسخ JSON نبود؛ از پیام پیش‌فرض بالا استفاده می‌شود
    }
    throw new ApiError(detail, response.status);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

interface ApiRequestOptions extends RequestInit {
  uploadProgress?: (percent: number) => void;
  allowImportConflict?: boolean;
  /** آیا هدر Authorization اضافه شود؟ پیش‌فرض: بله */
  auth?: boolean;
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { auth = true, headers, allowImportConflict, uploadProgress, ...rest } = options;

  const send = () => {
    const finalHeaders: Record<string, string> = {
      ...(rest.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(headers as Record<string, string> | undefined),
    };

    if (auth) {
      const token = getToken();
      if (token) {
        finalHeaders["Authorization"] = `Bearer ${token}`;
      }
    }

    // credentials: کوکی HttpOnly نشست (فقط روی مسیرهای /auth) هنگام ورود ست و هنگام خروج پاک شود
    if (uploadProgress && rest.body instanceof FormData) {
      const body = rest.body;
      return new Promise<Response>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        const cancel = () => xhr.abort();
        const aborted = () => reject(new DOMException("ارسال متوقف شد.", "AbortError"));
        if (rest.signal?.aborted) return aborted();
        xhr.open("POST", API_BASE_URL + path);
        xhr.withCredentials = true;
        xhr.timeout = 120000;
        Object.entries(finalHeaders).forEach(([name, value]) => xhr.setRequestHeader(name, value));
        xhr.upload.onprogress = e => {
          if (e.lengthComputable && e.total) uploadProgress(Math.floor(100 * e.loaded / e.total));
        };
        xhr.onabort = aborted;
        xhr.onerror = xhr.ontimeout = () => reject(new Error("پاسخ ارسال دریافت نشد. ابتدا ورودی‌های اخیر را بررسی کنید."));
        xhr.onload = () => resolve(new Response(xhr.status === 204 ? null : xhr.responseText, {status: xhr.status}));
        xhr.onloadend = () => rest.signal?.removeEventListener("abort", cancel);
        rest.signal?.addEventListener("abort", cancel, {once:true});
        xhr.send(body);
      });
    }
    return fetch(`${API_BASE_URL}${path}`, {
      ...rest,
      credentials: "include",
      headers: finalHeaders,
    });
  };

  return parseResponse<T>(await fetchWithSession(send, auth), allowImportConflict);
}

/**
 * ساختار عمومی پاسخ اندپوینت‌های GET List بک‌اند بعد از مهاجرت به
 * Cursor Pagination (بنگرید app/core/pagination.py). دیگر `total` وجود
 * ندارد — چون محاسبه‌ی COUNT(*) دقیق روی جدول‌های حجیم دقیقاً همان مشکل
 * کارایی‌ای است که این معماری قرار است حذفش کند.
 */
export interface CursorPageResponse<T> {
  items: T[];
  next_cursor: string | null;
  previous_cursor: string | null;
  has_next: boolean;
  has_previous: boolean;
}

/** باید با app.core.pagination.MAX_PAGE_SIZE بک‌اند یکی باشد. */
const MAX_PAGE_SIZE = 100;

/**
 * تمام صفحات یک اندپوینت Cursor-Paginated بک‌اند را پشت‌سرهم می‌خواند و
 * به‌صورت یک آرایه‌ی واحد برمی‌گرداند.
 *
 * چرا؟ بخش زیادی از UI فعلی (بورد کانبان، رهگیر وضعیت، صندوق پیشنهادها،
 * پنل مصاحبه‌های امروز) طوری نوشته شده که انتظار دارد کل لیست یک‌جا برگردد
 * (بدون دکمه‌ی «بیشتر»/اسکرول بی‌نهایت). این تابع همان رفتار را برای
 * کامپوننت‌ها حفظ می‌کند، درحالی‌که هر درخواست واقعی به بک‌اند همچنان
 * صفحه‌بندی‌شده و بهینه است — نه یک SELECT بدون سقف روی جدول‌های حجیم.
 *
 * برای لیست‌های واقعاً بزرگ (مثل هزاران رزومه)، گام بعدی طبیعی این است که
 * UI به Infinite Scroll/دکمه‌ی «بیشتر» با useInfiniteQuery مهاجرت کند و
 * این حلقه‌ی خودکار حذف شود؛ فعلاً برای هم‌خوانی کامل با رفتار فعلی UI
 * نگه داشته شده است.
 */
export async function fetchAllCursorPages<T>(
  path: string,
  options: { params?: Record<string, string>; auth?: boolean } = {},
): Promise<T[]> {
  const { params = {}, auth = true } = options;
  const items: T[] = [];
  let cursor: string | undefined;

  do {
    const searchParams = new URLSearchParams(params);
    searchParams.set("limit", String(MAX_PAGE_SIZE));
    if (cursor) {
      searchParams.set("cursor", cursor);
    }

    const data = await apiRequest<CursorPageResponse<T>>(`${path}?${searchParams.toString()}`, { auth });
    items.push(...data.items);
    cursor = data.has_next ? data.next_cursor ?? undefined : undefined;
  } while (cursor);

  return items;
}

/**
 * برای آپلود فایل (multipart/form-data) — عمداً هدر Content-Type دستی ست
 * نمی‌شود، چون مرورگر خودش باید boundary درست را برای FormData بسازد.
 */
export async function apiUploadFile<T>(path: string, formData: FormData): Promise<T> {
  const send = () => {
    const headers: Record<string, string> = {};
    const token = getToken();
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }

    return fetch(`${API_BASE_URL}${path}`, {
      method: "POST",
      headers,
      body: formData,
    });
  };

  return parseResponse<T>(await fetchWithSession(send, true));
}
