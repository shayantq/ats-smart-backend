/**
 * نگه‌داری access_token کاربر لاگین‌شده در localStorage (بنگرید pages/LoginPage.tsx).
 * عمر توکن کوتاه است (پیش‌فرض ۱۵ دقیقه)؛ بعد از انقضا، اولین درخواست با 401 رد می‌شود و
 * کاربر خودکار به صفحه‌ی ورود برمی‌گردد (بنگرید UNAUTHORIZED_EVENT در apiClient.ts).
 */

const TOKEN_STORAGE_KEY = "ats_smart_access_token";
const TOKEN_CHANGED = "ats:token-changed";

// شناسه‌ها فقط برای تشخیص تغییر نشست در مرورگر هستند. اعتبار توکن را سرور بررسی می‌کند.
export function sessionClaims(token: string | null) {
  const payload = token?.split(".")[1];
  if (!payload) return null;
  try {
    const { sub, tid, sid } = JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/")));
    if (typeof sub === "string" && typeof sid === "string" && sid) return { sub, tid, sid };
  } catch { /* نشست نامعتبر */ }
  return null;
}

export function sameSession(previous: string | null, current: string | null) {
  if (!previous || !current) return false;
  if (previous === current) return true;
  const a = sessionClaims(previous);
  const b = sessionClaims(current);
  return !!a && !!b && a.sub === b.sub && a.tid === b.tid && a.sid === b.sid;
}

export function subscribeToken(notify: () => void) {
  const changed = (event: StorageEvent) => {
    if (event.key === TOKEN_STORAGE_KEY || event.key === null) notify();
  };
  window.addEventListener(TOKEN_CHANGED, notify);
  window.addEventListener("storage", changed);
  return () => {
    window.removeEventListener(TOKEN_CHANGED, notify);
    window.removeEventListener("storage", changed);
  };
}

let isolated=false;
let transient:string|null=null;
export function getToken(): string | null {
  try{return isolated?transient:localStorage.getItem(TOKEN_STORAGE_KEY)}
  catch{isolated=true;return transient}
}

export function setToken(token: string): void {
  try{if(!isolated)localStorage.setItem(TOKEN_STORAGE_KEY, token)}
  catch{isolated=true}
  if(isolated)transient=token;
  window.dispatchEvent(new Event(TOKEN_CHANGED));
}

export function clearToken(): void {
  transient=null;
  try{localStorage.removeItem(TOKEN_STORAGE_KEY)}catch{isolated=true}
  window.dispatchEvent(new Event(TOKEN_CHANGED));
}
