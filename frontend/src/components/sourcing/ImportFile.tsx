import { useRef, useState } from "react";
import { CloudUpload, FileCheck2 } from "lucide-react";
export default function ImportFile({
  file,
  disabled,
  select,
}: {
  file: File | null;
  disabled: boolean;
  select: (f: File | null) => void;
}) {
  const ref = useRef<HTMLInputElement>(null),
    revision = useRef(0);
  const [drag, setDrag] = useState(false),
    [error, setError] = useState("");
  async function pick(files: FileList | null) {
    if (disabled || !files?.length) return;
    const token = ++revision.current,
      f = files[0];
    select(null);
    setError("");
    if (files.length !== 1)
      return setError("برای هر ورود یک فایل انتخاب کنید.");
    if (ref.current) ref.current.value = "";
    if (
      !/\.pdf$/i.test(f.name) ||
      !f.size ||
      (f.type && f.type !== "application/pdf")
    )
      return setError("یک فایل PDF غیرخالی انتخاب کنید.");
    if (f.size > 5242880)
      return setError("حجم فایل باید حداکثر ۵ مگابایت باشد.");
    try {
      const [start, end] = await Promise.all([
        f.slice(0, 12).text(),
        f.slice(-1024).text(),
      ]);
      if (token !== revision.current) return;
      if (
        !/^%PDF-(1\.[0-7]|2\.0)[\r\n]/.test(start) ||
        !end.trimEnd().endsWith("%%EOF")
      )
        return setError(
          "فایل ناقص است یا قالب PDF ندارد. خروجی تازه‌ای بگیرید.",
        );
      select(f.type ? f : new File([f], f.name, { type: "application/pdf" }));
    } catch {
      if (token === revision.current)
        setError("خواندن فایل ممکن نشد. دوباره انتخاب کنید.");
    }
  }
  return (
    <div>
      <label
        className="li-drop"
        data-drag={drag}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          void pick(e.dataTransfer.files);
        }}
      >
        <input
          aria-label="انتخاب فایل PDF"
          type="file"
          accept=".pdf,application/pdf"
          ref={ref}
          disabled={disabled}
          onChange={(e) => void pick(e.target.files)}
        />
        {file ? <FileCheck2 aria-hidden /> : <CloudUpload aria-hidden />}
        <strong dir="auto">
          {file ? file.name : "فایل PDF را اینجا رها کنید"}
        </strong>
        <span>
          {file
            ? (file.size / 1024).toLocaleString("fa-IR", {
                maximumFractionDigits: 1,
              }) + " کیلوبایت"
            : "خروجی متنی لینکدین، حداکثر ۵ مگابایت"}
        </span>
        <b>{file ? "تغییر فایل" : "انتخاب از دستگاه"}</b>
      </label>
      {file && (
        <button
          disabled={disabled}
          className="source-link mt-2"
          onClick={() => {
            revision.current++;
            select(null);
          }}
        >
          حذف فایل انتخابی
        </button>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
