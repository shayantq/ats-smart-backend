import { lazy, Suspense, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ToastProvider } from "./context/ToastContext";
import HRDashboard from "./pages/HRDashboard";
import LoginPage from "./pages/LoginPage";
import RegisterPage from "./pages/RegisterPage";
import { ACCOUNT_DELETED_EVENT, UNAUTHORIZED_EVENT } from "./services/apiClient";
import { fetchCurrentUser } from "./services/authApi";
import { logoutCurrentSession } from "./services/sessionsApi";
import { clearToken, getToken } from "./services/tokenStorage";
import { useAppDispatch, useAppSelector } from "./store/hooks";
import { clearUser, setUser } from "./store/slices/authSlice";
import ThemeControl from "./components/ThemeControl";
import {chooseJob,forgetReferral,publicEntry} from "./services/referralHint";
const PublicOpening = lazy(()=>import("./pages/PublicOpening"));

const ReferralEntry = lazy(() => import("./pages/ReferralEntry"));
const referral = location.hash.match(/^#(ref-invite)=([A-Za-z0-9_.-]{1,180})$/);
if (referral?.[1] === "ref-invite") history.replaceState(null,"",location.pathname);
const inviteToken = window.location.hash.match(/^#job-invite=([a-f0-9]{32}(?:\.[a-f0-9]{32}){1,2})$/)?.[1];
if (inviteToken) history.replaceState(null, "", location.pathname);
const opening=referral||inviteToken?undefined:publicEntry(new URL(location.href));
import { BrowserRouter } from "react-router-dom";



function App() {
  const [publicView,setPublicView]=useState(opening);
  useEffect(()=>{
    const navigate=()=>setPublicView(publicEntry(new URL(location.href)));
    window.addEventListener("popstate",navigate);
    const legacy=()=>{if(location.hash.startsWith("#ref="))navigate()};
    window.addEventListener("hashchange",legacy);
    return ()=>{window.removeEventListener("popstate",navigate);window.removeEventListener("hashchange",legacy)};
  },[]);
  const dispatch = useAppDispatch();
  const queryClient = useQueryClient();
  const user = useAppSelector((state) => state.auth.user);
  // اگر از قبل توکنی ذخیره شده، پیش از تصمیم‌گیری بین «صفحه‌ی ورود» و «پورتال» اعتبارش سنجیده می‌شود
  const [isRestoringSession, setIsRestoringSession] = useState(() => Boolean(getToken()));

  // صفحه‌ی ورود یا ثبت‌نام کارجو (برای کاربر واردنشده) + پیام موفقیت روی صفحه‌ی ورود
  const [authView, setAuthView] = useState<"login" | "register">("login");
  const [loginNotice, setLoginNotice] = useState<{ message: string; email: string } | null>(null);

  useEffect(() => {
    if (!isRestoringSession) return;
    fetchCurrentUser()
      .then((currentUser) => dispatch(setUser(currentUser)))
      .catch(() => clearToken())
      .finally(() => setIsRestoringSession(false));
  }, [isRestoringSession, dispatch]);

  // توکن منقضی/نامعتبر در هر درخواستی → بازگشت به صفحه‌ی ورود
  useEffect(() => {
    const handleUnauthorized = () => {
      dispatch(clearUser());
      queryClient.clear();
    };
    window.addEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
  }, [dispatch, queryClient]);

  // حذف حساب کارجو (ProfileTab): خروج و پیام تأیید روی صفحه‌ی ورود
  useEffect(() => {
    const handleAccountDeleted = () => {
      forgetReferral();
      clearToken();
      history.replaceState(null,"","/");
      setLoginNotice({ message: "حساب شما حذف شد و اطلاعات هویتی و فایل رزومه‌تان پاک شد.", email: "" });
      dispatch(clearUser());
      queryClient.clear();
    };
    window.addEventListener(ACCOUNT_DELETED_EVENT, handleAccountDeleted);
    return () => window.removeEventListener(ACCOUNT_DELETED_EVENT, handleAccountDeleted);
  }, [dispatch, queryClient]);

  function handleLogout() {
    forgetReferral();
    // نشست همین دستگاه سمت سرور هم باطل شود (کوکی Refresh Token دیگر قابل استفاده نیست)؛ خطای شبکه مانع خروج نمی‌شود
    logoutCurrentSession().catch(() => undefined);
    clearToken();
    history.replaceState(null,"","/");
    dispatch(clearUser());
    queryClient.clear(); // داده‌های کش‌شده‌ی کاربر قبلی برای کاربر بعدی نمی‌ماند
  }

  if (referral) return <Suspense fallback={<p role="status">در حال بررسی پیوند…</p>}>
    <ReferralEntry value={referral[2]}/>
  </Suspense>;

  if(publicView)return <Suspense fallback={<p role="status">دریافت فرصت شغلی…</p>}>
    <PublicOpening key={JSON.stringify(publicView)} entry={publicView} userRole={user?.role}
      onContinue={(job,register)=>{
        chooseJob(job);
        history.pushState(null,"",user&&user.role!=="Candidate"?"/":"/portal/profile");
        setAuthView(register?"register":"login");setPublicView(undefined);
      }}/>
  </Suspense>;

  if (isRestoringSession) {
    return <p className="p-6 text-center text-sm text-slate-600 dark:text-slate-300">در حال بارگذاری...</p>;
  }

  return (
    <ToastProvider>
      {inviteToken && !user && <p dir="rtl" className="bg-wash p-4 text-center text-ink">
        برای بررسی دعوت شغلی با ایمیل دریافت‌کننده وارد شوید یا با همان ایمیل حساب کارجو بسازید.
      </p>}
      {user === null && <div className="flex justify-end px-4 py-3"><ThemeControl /></div>}
      {user === null ? (
        authView === "register" ? (
          <RegisterPage
            onRegistered={(email) => {
              setLoginNotice({ message: "ثبت‌نام انجام شد؛ حالا وارد شوید.", email });
              setAuthView("login");
            }}
            onBackToLogin={() => setAuthView("login")}
          />
        ) : (
          <LoginPage
            key={loginNotice?.email ?? ""}
            notice={loginNotice?.message ?? null}
            initialEmail={loginNotice?.email ?? ""}
            onRegisterClick={() => {
              setLoginNotice(null);
              setAuthView("register");
            }}
          />
        )
      ) : (
        <BrowserRouter><HRDashboard key={user.id+":"+user.tenant_id+":"+user.role} onLogout={handleLogout} invite={inviteToken}/></BrowserRouter>
      )}
    </ToastProvider>
  );
}

export default App;
