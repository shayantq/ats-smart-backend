/**
 * سیستم سبک Toast Notification (بدون وابستگی به کتابخانه‌ی جانبی).
 * از useToast() در هر کامپوننتی که داخل ToastProvider است استفاده کنید.
 */

import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

type ToastType = "success" | "error";

interface ToastItem {
  id: number;
  message: string;
  type: ToastType;
}

interface ToastContextValue {
  showToast: (message: string, type?: ToastType) => void;
}

const ToastContext = createContext<ToastContextValue | undefined>(undefined);

let nextToastId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const showToast = useCallback((message: string, type: ToastType = "success") => {
    const id = nextToastId++;
    setToasts((prev) => [...prev, { id, message, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((toast) => toast.id !== id));
    }, 4000);
  }, []);

  return (
    <ToastContext.Provider value={{ showToast }}>
      {children}
      <div className="fixed bottom-4 left-1/2 z-50 flex w-[calc(100%-2rem)] max-w-sm -translate-x-1/2 flex-col gap-2 sm:left-auto sm:right-4 sm:w-auto sm:translate-x-0">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.type==="error"?"alert":"status"}
            className={`rounded-lg px-4 py-3 text-sm font-medium text-white dark:text-slate-100 shadow-lg ${
              toast.type === "success" ? "bg-emerald-700 dark:bg-emerald-700" : "bg-red-600 dark:bg-red-700"
            }`}
          >
            {toast.message}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error("useToast باید داخل ToastProvider استفاده شود.");
  }
  return context;
}
