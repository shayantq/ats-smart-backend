import { Layers3 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError } from "../services/apiClient";
import { fetchCurrentUser, login } from "../services/authApi";
import { clearToken, setToken } from "../services/tokenStorage";
import { useAppDispatch } from "../store/hooks";
import { setUser } from "../store/slices/authSlice";

/**
 * صفحه‌ی ورود: ایمیل + رمز عبور → POST /auth/login → ذخیره‌ی توکن → GET /auth/me →
 * ثبت کاربر در Redux؛ App.tsx بر اساس نقش، کاربر را به پورتال مناسبش هدایت می‌کند.
 */
interface LoginPageProps {
  /** پیام موفقیت (مثلاً بعد از ثبت‌نام یا حذف حساب) */
  notice?: string | null;
  initialEmail?: string;
  onRegisterClick?: () => void;
}

export default function LoginPage({ notice = null, initialEmail = "", onRegisterClick }: LoginPageProps = {}) {
  const dispatch = useAppDispatch();
  const [email, setEmail] = useState(initialEmail);
  const [password, setPassword] = useState("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setIsSubmitting(true);

    try {
      const tokens = await login(email.trim(), password);
      setToken(tokens.access_token);
      dispatch(setUser(await fetchCurrentUser()));
    } catch (error) {
      clearToken();
      if (error instanceof ApiError && error.status === 401) {
        setErrorMessage("ایمیل یا رمز عبور نادرست است.");
      } else if (error instanceof ApiError && error.status === 429) {
        setErrorMessage("تعداد تلاش‌های ورود زیاد بوده؛ یک دقیقه‌ی دیگر دوباره امتحان کنید.");
      } else if (error instanceof ApiError && error.status === 422) {
        setErrorMessage("قالب ایمیل را بررسی کنید و دوباره تلاش کنید.");
      } else if (error instanceof ApiError && error.status >= 500) {
        setErrorMessage("سرویس ورود موقتاً در دسترس نیست. کمی بعد دوباره تلاش کنید.");
      } else {
        setErrorMessage("ارتباط با سرور برقرار نشد. لطفاً دوباره تلاش کنید.");
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="auth-page flex min-h-screen items-center justify-center bg-slate-100 dark:bg-slate-900 p-4">
      <form
        onSubmit={handleSubmit}
        aria-labelledby="login-title"
        className="w-full max-w-sm rounded-xl border border-slate-200 dark:border-slate-500 bg-white dark:bg-slate-800 p-6 shadow-sm"
      >
        <Layers3 aria-hidden="true" size={42} className="auth-mark" />
        <h1 id="login-title" className="mb-1 text-xl font-bold text-slate-800 dark:text-slate-200">
          ورود به ATS Smart
        </h1>
        <p className="mb-6 text-sm text-slate-600 dark:text-slate-300">سامانه‌ی هوشمند جذب و استخدام</p>

        {notice && (
          <p role="status" className="mb-4 rounded-md bg-green-50 dark:bg-green-950 p-2 text-sm text-green-700 dark:text-green-300">
            {notice}
          </p>
        )}

        <label htmlFor="login-email" className="mb-1 block text-sm font-semibold text-slate-700 dark:text-slate-200">
          ایمیل
        </label>
        <input
          id="login-email" name="email" spellCheck={false}
          type="email"
          dir="ltr"
          autoComplete="username"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          className="mb-4 w-full rounded-md border border-slate-500 dark:border-slate-500 px-3 py-2 text-sm focus:border-blue-500 dark:focus:border-blue-400 focus:outline-none"
        />

        <label htmlFor="login-password" className="mb-1 block text-sm font-semibold text-slate-700 dark:text-slate-200">
          رمز عبور
        </label>
        <input
          id="login-password" name="password"
          type="password"
          dir="ltr"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          className="mb-4 w-full rounded-md border border-slate-500 dark:border-slate-500 px-3 py-2 text-sm focus:border-blue-500 dark:focus:border-blue-400 focus:outline-none"
        />

        {errorMessage && (
          <p role="alert" className="mb-4 rounded-md bg-red-50 dark:bg-red-950 p-2 text-sm text-red-600 dark:text-red-300">
            {errorMessage}
          </p>
        )}

        <button
          type="submit"
          disabled={isSubmitting}
          className="w-full rounded-md bg-blue-600 dark:bg-blue-700 py-2 text-sm font-semibold text-white dark:text-slate-100 hover:bg-blue-700 dark:hover:bg-blue-800 disabled:opacity-60"
        >
          {isSubmitting ? "در حال ورود..." : "ورود"}
        </button>
        {onRegisterClick && (
          <button
            type="button"
            onClick={onRegisterClick}
            className="mt-3 min-h-11 w-full text-center text-xs font-semibold text-blue-600 dark:text-blue-300 hover:underline"
          >
            کارجو هستید و حساب ندارید؟ ثبت‌نام
          </button>
        )}
      </form>
    </main>
  );
}
