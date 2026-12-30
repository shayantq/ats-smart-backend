import {
  useState,
  useEffect,
  useId,
  useRef,
  type ReactNode,
  type ButtonHTMLAttributes,
} from "react";
import {
  X,
  LoaderCircle,
  AlertCircle,
  CloudUpload,
  FileCheck2,
  type LucideIcon,
} from "lucide-react";

export function Button({
  primary,
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { primary?: boolean }) {
  return (
    <button
      type="button"
      className={`ui-button ${primary ? "primary" : ""} ${className}`}
      {...props}
    />
  );
}
export function EmptyState({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-view">
      <span>
        <Icon size={24} aria-hidden />
      </span>
      <strong>{title}</strong>
      {children}
    </div>
  );
}

export function PdfPicker({
  name,
  label,
  mb,
  disabled,
  onFile,
}: {
  name?: string;
  label: string;
  mb: number;
  disabled?: boolean;
  onFile?: (file: File | null) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const id = useId();
  useEffect(() => {
    const form = ref.current?.form;
    const clear = () => {
      setFile(null);
      setError("");
      ref.current?.setCustomValidity("");
    };
    form?.addEventListener("reset", clear);
    return () => form?.removeEventListener("reset", clear);
  }, []);
  function update(
    input: HTMLInputElement,
    next: File | null = input.files?.[0] ?? null,
  ) {
    const issue =
      next && (!/\.pdf$/i.test(next.name) || !next.size)
        ? "یک فایل PDF غیرخالی انتخاب کنید."
        : next && next.size > mb * 1024 * 1024
          ? "حجم فایل بیشتر از حد مجاز است."
          : "";
    if (issue) input.value = "";
    input.setCustomValidity(issue);
    setError(issue);
    setFile(issue ? null : next);
    onFile?.(issue ? null : next);
  }
  return (
    <div className="pdf-picker">
      <label>
        <span>{label}</span>
        <span className="pick-area">
          {file ? <FileCheck2 aria-hidden /> : <CloudUpload aria-hidden />}
          <strong dir="auto">{file?.name ?? "انتخاب فایل PDF"}</strong>
          <small>
            {file
              ? "برای جایگزینی، فایل دیگری انتخاب کنید"
              : "یا فایل را اینجا رها کنید"}
          </small>
          <input
            ref={ref}
            type="file"
            aria-label={label}
            aria-invalid={!!error}
            aria-describedby={error ? id : undefined}
            name={name}
            accept="application/pdf,.pdf"
            disabled={disabled}
            onChange={(ev) => update(ev.currentTarget)}
          />
        </span>
      </label>
      {error && (
        <p id={id} role="alert">
          {error}
        </p>
      )}
      {(file || error) && (
        <Button
          disabled={disabled}
          onClick={() => {
            const el = ref.current!;
            el.value = "";
            update(el, null);
            el.focus();
          }}
        >
          پاک کردن انتخاب
        </Button>
      )}
    </div>
  );
}

export function Loading() {
  return (
    <div className="ui-status" role="status">
      <LoaderCircle
        className="motion-safe:animate-spin"
        aria-hidden
        size={18}
      />
      در حال دریافت داده‌ها…
    </div>
  );
}
export function Problem({
  children,
  retry,
}: {
  children: ReactNode;
  retry?: () => void;
}) {
  return (
    <div role="alert" className="ui-status">
      <AlertCircle size={18} aria-hidden />
      {children}
      {retry && <Button onClick={retry}>تلاش مجدد</Button>}
    </div>
  );
}
export function Dialog({
  title,
  children,
  onClose,
  busy = false,
  className = "",
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  busy?: boolean;
  className?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null),
    id = useId();
  useEffect(() => {
    const d = ref.current!,
      trigger = document.activeElement;
    d.showModal();
    (
      d.querySelector<HTMLElement>("[data-start]") ?? d.querySelector("button")
    )?.focus();
    return () => {
      d.close();
      if (trigger instanceof HTMLElement && trigger.isConnected)
        trigger.focus({ preventScroll: true });
      else if (document.activeElement === document.body)
        (
          document.querySelector<HTMLElement>(".member-scroll") ??
          document.getElementById("main-content")
        )?.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog
      ref={ref}
      onClick={(e) => {
        if (
          e.target !== e.currentTarget ||
          busy ||
          !["nav-sheet", "crm-drawer"].includes(className)
        )
          return;
        const rect = e.currentTarget.getBoundingClientRect();
        if (e.clientX < rect.left || e.clientX > rect.right) onClose();
      }}
      aria-labelledby={id}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      className={"ui-dialog " + className}
    >
      <div className="ui-dialog-title">
        <h2 id={id}>{title}</h2>
        <Button aria-label="بستن" disabled={busy} onClick={onClose}>
          <X aria-hidden size={18} />
        </Button>
      </div>
      {children}
    </dialog>
  );
}
export function Menu({
  label,
  children,
  trigger,
}: {
  label: string;
  children: ReactNode;
  trigger: ReactNode;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (e: Event) => {
      if (ref.current && !ref.current.contains(e.target as Node))
        ref.current.open = false;
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("focusin", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("focusin", close);
    };
  }, []);
  return (
    <details
      className="ui-menu"
      ref={ref}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.currentTarget.open = false;
          e.currentTarget.querySelector("summary")?.focus();
        }
      }}
    >
      <summary aria-label={label}>{trigger}</summary>
      <div
        onClick={(e) => {
          if ((e.target as Element).closest("a,button"))
            ref.current!.open = false;
        }}
      >
        {children}
      </div>
    </details>
  );
}
