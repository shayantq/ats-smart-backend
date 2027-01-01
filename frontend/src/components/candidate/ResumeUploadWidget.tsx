import { useRef, useState, type DragEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { fetchActiveJobs } from "../../services/jobsApi";
import {
  checkRecordedUpload,
  uploadResume,
} from "../../services/candidatesApi";
import { useToast } from "../../context/ToastContext";
import { ApiError, apiRequest } from "../../services/apiClient";
import {
  activeJob,
  checkedHint,
  chooseJob,
  forgetReferral,
  referralHint,
} from "../../services/referralHint";
import { useAppSelector } from "../../store/hooks";

const ALLOWED_EXTENSIONS = [".pdf", ".docx"];

export default function ResumeUploadWidget() {
  const { showToast } = useToast();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [selectedJobId, setSelectedJobId] = useState(() => activeJob() || "");
  const manualCode = useRef(false);
  const [code, setCode] = useState(() => referralHint()?.code || "");
  const [notice, setNotice] = useState("");
  const account = useAppSelector((s) => s.auth.user);
  const confirmed = useQuery({
    queryKey: ["confirmed-referrals", account?.id],
    enabled: !!account,
    queryFn: () => apiRequest<{ job_id: string }[]>("/referrals/confirmed/"),
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const verified = confirmed.data?.some(
    (item) => item.job_id === selectedJobId,
  );
  const verify = useMutation({
    mutationFn: async () => {
      const hint =
        manualCode.current || referralHint(selectedJobId)?.code === code.trim()
          ? await checkedHint(selectedJobId, code.trim())
          : undefined;
      if (!hint) throw new Error("invalid");
      return apiRequest("/referrals/signup/", {
        method: "POST",
        body: JSON.stringify({
          email: account?.email,
          code: hint.code,
          job_id: hint.job,
          tenant_id: hint.tenant,
          visit_id: hint.visit,
        }),
      });
    },
    onSuccess: () =>
      setNotice(
        "قبل از ارسال رزومه، دعوت ایمیلی را تأیید و وضعیت را تازه کنید.",
      ),
    onError: () => setNotice("امکان ارسال دعوت نبود. کد معرفی را بررسی کنید."),
  });
  const [isDragOver, setIsDragOver] = useState(false);

  const { data: jobs = [] } = useQuery({
    queryKey: ["jobs", "active"],
    queryFn: fetchActiveJobs,
  });

  // درخواست ناهمگام (fetch) است، پس UI هیچ‌وقت قفل نمی‌شود؛ فقط دکمه‌ی ارسال
  // در حالت "در حال ارسال" می‌رود و بلافاصله بعد از پاسخ سرور، Toast موفقیت نشان داده می‌شود.
  const uploadMutation = useMutation({
    mutationFn: uploadResume,
    onSuccess: (result, submitted) => {
      forgetReferral(submitted.jobId);
      showToast(result.message || "رزومه دریافت شد.", "success");
      setNotice("");
      setCode("");
      setSelectedFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
    },
    onError: async (error, submitted) => {
      if (!(error instanceof ApiError) || error.status >= 500) {
        const receipt = await checkRecordedUpload(
          submitted.jobId,
          submitted.file,
        ).catch(() => undefined);
        if (receipt?.recorded) {
          forgetReferral(submitted.jobId);
          setCode("");
          setSelectedFile(null);
          if (fileInputRef.current) fileInputRef.current.value = "";
          setNotice(
            (receipt.queue_unavailable
              ? "درخواست ثبت شد، اما صف تحلیل موقتاً در دسترس نیست. "
              : "ثبت درخواست تأیید شد. ") + (receipt.message ?? ""),
          );
          return;
        }
      }
      const message =
        error instanceof ApiError
          ? error.message
          : "آپلود رزومه با خطا مواجه شد.";
      showToast(message, "error");
    },
  });

  function isAllowedFile(file: File): boolean {
    const lowerName = file.name.toLowerCase();
    return ALLOWED_EXTENSIONS.some((extension) =>
      lowerName.endsWith(extension),
    );
  }

  function handleFileSelected(file: File | undefined) {
    if (!file) return;
    if (!isAllowedFile(file)) {
      showToast("فقط فایل PDF یا DOCX پذیرفته می‌شود.", "error");
      return;
    }
    setSelectedFile(file);
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragOver(false);
    handleFileSelected(event.dataTransfer.files[0]);
  }

  function handleSubmit() {
    if (!selectedFile || !selectedJobId || uploadMutation.isPending) return;
    uploadMutation.mutate({
      jobId: selectedJobId,
      file: selectedFile,
      ...(code.trim() &&
      (manualCode.current || referralHint(selectedJobId)?.code === code.trim())
        ? { referralCode: code.trim() }
        : {}),
    });
  }

  return (
    <div className="editorial-panel">
      <h3 className="mb-5 text-heading text-ink">آپلود رزومه</h3>

      <label className="mb-3 block text-caption font-medium text-muted">
        آگهی شغلی مقصد
        <select
          disabled={uploadMutation.isPending || verify.isPending}
          value={selectedJobId}
          onChange={(event) => {
            const id = event.target.value;
            setSelectedJobId(id);
            setNotice("");
            manualCode.current = false;
            chooseJob(id);
            setCode(referralHint(id)?.code ?? "");
          }}
          className="candidate-field mt-2"
        >
          <option value="">-- انتخاب کنید --</option>
          {jobs.map((job) => (
            <option key={job.job_id} value={job.job_id}>
              {job.title}
            </option>
          ))}
        </select>
      </label>

      <div className="source-box mb-4 text-sm">
        <label>
          کد معرفی اختیاری
          <input
            dir="ltr"
            className="candidate-field mt-1"
            disabled={uploadMutation.isPending || verify.isPending}
            value={code}
            maxLength={22}
            onChange={(e) => {
              manualCode.current = true;
              setCode(e.target.value);
              setNotice("");
            }}
          />
        </label>
        {verified ? (
          <p>
            تأیید ایمیل ثبت شده است. اولین معرفی معتبر هنگام ارسال بررسی می‌شود.
          </p>
        ) : (
          <p>
            برای استفاده از معرفی، پیش از ارسال رزومه پیوند ایمیل را تأیید کنید.
            درخواست بدون تأیید به‌صورت مستقل ثبت می‌شود.
          </p>
        )}
        {code && account && !verified && (
          <button
            type="button"
            className="source-link"
            disabled={verify.isPending || uploadMutation.isPending}
            onClick={() => verify.mutate()}
          >
            دریافت تأییدیه معرفی
          </button>
        )}
        {account && (
          <button
            type="button"
            className="source-link"
            onClick={() => confirmed.refetch()}
          >
            بررسی دوبارهٔ معرفی
          </button>
        )}
        {notice && <p role="status">{notice}</p>}
      </div>
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setIsDragOver(true);
        }}
        onDragLeave={() => setIsDragOver(false)}
        onDrop={handleDrop}
        className={`rounded-sm border border-dashed p-6 text-center text-sm transition-colors duration-200 ${
          isDragOver
            ? "border-slate-500 dark:border-slate-500 bg-wash"
            : "border-rule text-muted"
        }`}
      >
        {selectedFile ? (
          <p className="font-medium text-ink [overflow-wrap:anywhere]">
            <bdi>{selectedFile.name}</bdi>
          </p>
        ) : (
          <p>فایل PDF یا DOCX را اینجا رها کن یا با دکمهٔ زیر انتخاب کن.</p>
        )}
        <button
          type="button"
          className="mt-3 border-b border-slate-400 dark:border-slate-500 px-2 py-1 text-ink hover:bg-wash"
          onClick={() => fileInputRef.current?.click()}
        >
          انتخاب فایل رزومه
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept=".pdf,.docx"
          aria-label="فایل رزومه"
          className="hidden"
          onChange={(event) => handleFileSelected(event.target.files?.[0])}
        />
      </div>

      <button
        onClick={handleSubmit}
        disabled={
          !selectedFile ||
          !selectedJobId ||
          uploadMutation.isPending ||
          verify.isPending
        }
        className="mt-3 w-full rounded-md bg-ink dark:bg-slate-700 px-4 py-2 text-sm font-semibold text-white dark:text-slate-100 transition-colors hover:bg-slate-700 dark:hover:bg-slate-700 disabled:cursor-not-allowed disabled:bg-slate-300 dark:disabled:bg-slate-700"
      >
        {uploadMutation.isPending ? "در حال ارسال..." : "ارسال رزومه"}
      </button>
    </div>
  );
}
