import { useEffect, useRef, useState } from "react";
import { Room, RoomEvent, Track } from "livekit-client";
import { apiRequest } from "../services/apiClient";
import { getToken } from "../services/tokenStorage";
import InterviewStage from "../components/interview/InterviewStage";

interface RoomState {
  role: "candidate" | "interviewer";
  consent_version: string;
  consent_status: "pending" | "accepted" | "declined" | "withdrawn";
  recording_status: string;
  can_join: boolean;
}
interface JoinResponse { server_url: string; token: string; state: RoomState }
type Device = "mic" | "camera";
const touchDevice = () => navigator.maxTouchPoints > 0 || /Android|iPhone|iPad/i.test(navigator.userAgent);

async function deviceMessage(kind: Device, reason: unknown) {
  const label = kind === "mic" ? "میکروفون" : "دوربین";
  switch ((reason as { name?: string } | null)?.name) {
    case "NotAllowedError":
    case "SecurityError": {
      const feature = kind === "mic" ? "microphone" : "camera";
      const policy = (document as Document & { featurePolicy?: { allowsFeature(name: string): boolean } }).featurePolicy;
      if (policy?.allowsFeature(feature) === false) {
        return `دسترسی به ${label} در این صفحه محدود شده است. لینک اتاق را مستقیم در مرورگر باز کنید. (P1)`;
      }
      let permission: PermissionState | undefined;
      try {
        permission = (await navigator.permissions.query({ name: feature as PermissionName })).state;
      } catch { /* برخی مرورگرها استعلام این مجوز را پشتیبانی نمی‌کنند. */ }
      const status = permission === "granted" ? "مجاز (P2)" : permission === "denied" ? "رد شده (P3)" :
        permission === "prompt" ? "نیازمند تأیید (P4)" : "نامشخص (P5)";
      const hint = permission === "denied" ? "مجوز همین سایت و برنامهٔ مرورگر را بررسی کنید." :
        "مجوز برنامهٔ مرورگر و کلید سراسری دسترسی دستگاه را بررسی کنید.";
      return `دسترسی به ${label} برقرار نشد. سیاست صفحه: ${policy ? "مجاز" : "نامشخص"}، مجوز مرورگر: ${status}. ${hint}`;
    }
    case "NotFoundError": return `${label} پیدا نشد. صفحه را در مرورگر اصلی گوشی باز کنید.`;
    case "NotReadableError": return `${label} در دسترس نیست. برنامه‌های دیگری را که از آن استفاده می‌کنند ببندید.`;
    case "OverconstrainedError": return `تنظیمات ${label} با این دستگاه سازگار نیست.`;
    default: return `فعال‌سازی یا ارسال ${label} انجام نشد. دوباره تلاش کنید.`;
  }
}

// Lobby estimates in milliseconds. Variation is the range of successful HTTP samples.
const networkPolicy = {
  samples: 5, minimum: 3, timeout: 3000,
  good: { median: 150, variation: 80 },
  moderate: { median: 350, variation: 200 },
};

const networkMessages = {
  idle: "هنوز آزمایش نشده است.",
  testing: "در حال آزمایش شبکه…",
  offline: "مرورگر آفلاین است. اتصال اینترنت را بررسی کنید.",
  unavailable: "سنجش کیفیت در دسترس نیست. اتصال یا دسترسی به سرور را بررسی کنید.",
  good: "خوب — پاسخ‌های سرور سریع و پایدار بودند.",
  moderate: "متوسط — برای کاهش تأخیر، دانلودهای هم‌زمان را متوقف کنید.",
  poor: "ضعیف — در صورت امکان از اتصال پایدارتری استفاده کنید و دوباره آزمایش کنید.",
};

type NetworkResult = {
  status: keyof typeof networkMessages;
  median?: number;
  variation?: number;
  failed?: number;
  timedOut?: number;
};

function assessNetwork(samples: number[], timedOut: number): NetworkResult {
  const { minimum, good, moderate } = networkPolicy;
  const failed = networkPolicy.samples - samples.length;
  if (samples.length < minimum) return { status: "unavailable", failed, timedOut };
  const sorted = [...samples].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  const median = sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  const variation = sorted[sorted.length - 1] - sorted[0];
  const status = failed ? "poor" :
    median <= good.median && variation <= good.variation ? "good" :
    median <= moderate.median && variation <= moderate.variation ? "moderate" : "poor";
  return { status, median, variation, failed, timedOut };
}

function LobbyNetwork({ button }: { button: string }) {
  const supported = typeof AbortController === "function" && typeof window.performance?.now === "function"
    && typeof window.fetch === "function";
  const ready = supported ? "idle" : "unavailable";
  const [result, setResult] = useState<NetworkResult>(() => ({
    status: navigator.onLine === false ? "offline" : ready,
  }));
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    function cancel() {
      active.current?.abort();
      active.current = null;
    }
    function offline() {
      cancel();
      setResult({ status: "offline" });
    }
    function online() {
      setResult(previous => previous.status === "offline" ? { status: ready } : previous);
    }
    window.addEventListener("offline", offline);
    window.addEventListener("online", online);
    return () => {
      cancel();
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", online);
    };
  }, [ready]);

  async function measure() {
    if (active.current || !supported || result.status === "offline") return;
    setResult({ status: "testing" });
    const samples: number[] = [];
    let timedOut = 0;
    for (let index = 0; index < networkPolicy.samples; index++) {
      const request = new AbortController();
      active.current = request;
      const timer = window.setTimeout(() => request.abort(), networkPolicy.timeout);
      const aborted = new Promise<null>(resolve => {
        request.signal.addEventListener("abort", () => {
          window.clearTimeout(timer);
          resolve(null);
        }, { once: true });
      });
      try {
        const start = performance.now();
        const response = await Promise.race([aborted, apiRequest<{ status: string }>("/health", {
          auth: false, cache: "no-store", signal: request.signal, redirect: "error",
        })]);
        const elapsed = performance.now() - start;
        if (!request.signal.aborted && response?.status === "ok") samples.push(elapsed);
      } catch {
        // HTTP errors and rejected requests count as failures, never as latency samples.
      } finally {
        window.clearTimeout(timer);
      }
      if (active.current !== request) return;
      if (request.signal.aborted) timedOut++;
    }
    active.current = null;
    setResult(assessNetwork(samples, timedOut));
  }

  const number = (value: number) => value.toLocaleString("fa-IR", { maximumFractionDigits: 1 });
  const tone = result.status === "good" ? "text-emerald-800 dark:text-emerald-300" :
    result.status === "moderate" ? "text-amber-800 dark:text-amber-300" :
    ["poor", "offline", "unavailable"].includes(result.status) ? "text-red-700 dark:text-red-300" : "text-ink";
  return <section aria-label="کیفیت شبکه" className="grid min-w-0 gap-2 rounded-2xl border border-rule bg-[var(--surface)] p-4 text-sm sm:grid-cols-[1fr_auto] sm:gap-x-6 sm:p-5">
    <h2 className="flex items-center gap-2 text-base font-semibold">
      <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M3 19v-2m6 2v-6m6 6V9m6 10V5" />
      </svg>کیفیت شبکه
    </h2>
    <div role="status" aria-live="polite" aria-atomic="true" className={`sm:col-start-1 ${tone}`}>
      <p>{!supported && result.status !== "offline" ? "این مرورگر از سنجش شبکه پشتیبانی نمی‌کند." : networkMessages[result.status]}</p>
      {result.median !== undefined && result.variation !== undefined && <>
        <p>میانهٔ تأخیر رفت‌وبرگشت HTTP: {number(result.median)} میلی‌ثانیه</p>
        <p>دامنهٔ تغییر تأخیر HTTP: {number(result.variation)} میلی‌ثانیه</p>
      </>}
      {result.failed !== undefined && <p>درخواست‌های ناموفق HTTP: {number(result.failed)} از {number(networkPolicy.samples)}
        {" "}(پایان مهلت: {number(result.timedOut ?? 0)})</p>}
    </div>
    <p className="text-caption text-muted sm:col-start-1">این برآورد فقط پاسخ سرور را می‌سنجد و اتصال یا کیفیت تماس تصویری را تضمین نمی‌کند.</p>
    <button type="button" className={button + " sm:col-start-2 sm:row-start-1 sm:row-span-3 sm:self-center"} disabled={!supported || result.status === "offline" || result.status === "testing"}
      onClick={measure}>{result.failed === undefined ? "آزمایش شبکه" : "تکرار آزمایش شبکه"}</button>
  </section>;
}

function useLobbyDevices(path: string, connected: boolean) {
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const refresh = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (connected) return;
    const media = navigator.mediaDevices;
    if (!media?.enumerateDevices) {
      setError("فهرست دستگاه‌ها در این مرورگر در دسترس نیست.");
      return;
    }
    let revision = 0;
    async function readDevices() {
      const current = ++revision;
      setLoading(true);
      try {
        const list = await media.enumerateDevices();
        if (revision !== current) return;
        setDevices(list);
        setError("");
      } catch {
        if (revision === current) setError("دریافت فهرست دستگاه‌ها انجام نشد.");
      } finally {
        if (revision === current) setLoading(false);
      }
    }
    refresh.current = readDevices;
    void readDevices();
    media.addEventListener?.("devicechange", readDevices);
    return () => {
      revision++;
      refresh.current = () => undefined;
      media.removeEventListener?.("devicechange", readDevices);
    };
  }, [path, connected]);

  return { devices, loading, error, refresh: () => refresh.current() };
}

function useLobbyInput(devices: MediaDeviceInfo[], kind: "audioinput" | "videoinput") {
  const [id, select] = useState("");
  const pending = useRef<Promise<MediaStream> | null>(null);
  const inputs = devices.filter(device => device.kind === kind);
  const missing = !!id && !inputs.some(device => device.deviceId === id);
  const label = kind === "audioinput" ? "میکروفون" : "دوربین";

  // Serialize permission requests per input and skip superseded selections.
  async function capture(next: string, current: () => boolean) {
    if (pending.current) await pending.current.catch(() => undefined);
    if (!current()) return;
    const constraint = next ? { deviceId: { exact: next } } : true;
    const request = navigator.mediaDevices.getUserMedia(kind === "audioinput"
      ? { audio: constraint, video: false } : { video: constraint, audio: false });
    pending.current = request;
    try {
      const stream = await request;
      if (current()) return stream;
      stream.getTracks().forEach(track => track.stop());
    } finally {
      pending.current = null;
    }
  }

  function dropdown(onChange: (next: string) => void) {
    return <label className="grid min-w-0 grid-cols-1 gap-1.5 text-sm font-medium">
      انتخاب {label}
      <select className="min-h-12 w-full min-w-0 truncate rounded-xl border border-slate-400 bg-paper px-3 py-2 font-normal text-ink focus-visible:outline-2 dark:border-slate-500 dark:bg-slate-900"
        aria-label={`انتخاب ${label}`} value={id} onChange={event => {
          const next = event.target.value;
          if (next === id) return;
          select(next);
          onChange(next);
        }}>
        <option value="">پیش‌فرض سیستم</option>
        {missing && <option value={id} disabled>{label} انتخاب‌شده در دسترس نیست</option>}
        {inputs.map(({ deviceId, label: name }, index) =>
          <option key={deviceId || index} value={deviceId || "unidentified-" + index} disabled={!deviceId}>
            {name.trim() || label + " " + (index + 1).toLocaleString("fa-IR")}
          </option>)}
      </select>
      {(!inputs.length || missing) && <span role="status" className="text-caption text-muted">{missing
        ? label + " قطع شده است. دستگاه دیگری انتخاب کنید."
        : "فعلاً " + label + " قابل شناسایی نیست."}</span>}
    </label>;
  }
  return { id, missing, capture, dropdown, reset: () => select("") };
}

function LobbyMicrophone({ button, input, refresh }: {
  button: string; input: ReturnType<typeof useLobbyInput>; refresh: () => void;
}) {
  const [status, setStatus] = useState<"idle" | "starting" | "resuming" | "active">("idle");
  const [error, setError] = useState("");
  const [level, setLevel] = useState(0);
  const release = useRef<(() => void) | null>(null);

  useEffect(() => () => { release.current?.(); }, []);

  function stop(message = "") {
    release.current?.();
    setLevel(0);
    setStatus("idle");
    setError(message);
  }

  useEffect(() => {
    if (input.missing && release.current) stop("میکروفون انتخاب‌شده قطع شد.");
  }, [input.missing]);

  async function start(id = input.id) {
    if (release.current) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
      setError("آزمایش میکروفون در این مرورگر در دسترس نیست.");
      return;
    }

    let stream: MediaStream | undefined;
    let context: AudioContext | undefined;
    let source: MediaStreamAudioSourceNode | undefined;
    let analyser: AnalyserNode | undefined;
    let frame: number | undefined;
    const cleanup = () => {
      release.current = null;
      if (frame !== undefined) cancelAnimationFrame(frame);
      stream?.getTracks().forEach(track => {
        track.onended = null;
        track.stop();
      });
      source?.disconnect();
      analyser?.disconnect();
      if (context && context.state !== "closed") void context.close().catch(() => undefined);
    };
    release.current = cleanup;
    setError("");
    setStatus("starting");
    try {
      stream = await input.capture(id, () => release.current === cleanup);
      if (!stream) return;
      if (release.current !== cleanup) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      refresh();
      stream.getTracks().forEach(track => {
        track.onended = () => {
          if (release.current === cleanup) stop("ارتباط با میکروفون قطع شد. دوباره تلاش کنید.");
        };
      });
      context = new AudioContext();
      source = context.createMediaStreamSource(stream);
      analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);
      if (context.state === "suspended") {
        setStatus("resuming");
        await context.resume();
      }
      if (release.current !== cleanup) return;

      const meter = analyser;
      const samples = new Float32Array(meter.fftSize);
      const update = () => {
        if (release.current !== cleanup) return;
        meter.getFloatTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        // Map RMS from -60 dBFS to 0 dBFS onto the display range.
        const db = 10 * Math.log10(Math.max(energy / samples.length, 1e-6));
        setLevel(Math.min(100, Math.round((db + 60) * 100 / 60)));
        frame = requestAnimationFrame(update);
      };
      setStatus("active");
      update();
    } catch (reason) {
      if (release.current !== cleanup) return;
      const name = (reason as { name?: string } | null)?.name;
      if (name === "NotAllowedError" || name === "SecurityError") {
        stop("اجازهٔ دسترسی به میکروفون داده نشد. مجوز مرورگر را بررسی کنید.");
      } else if (name === "NotFoundError" || name === "OverconstrainedError") {
        stop("میکروفون پیدا نشد. اتصال آن را بررسی کنید.");
      } else if (name === "NotReadableError") {
        stop("میکروفون در دسترس نیست. برنامه‌های دیگری را که از آن استفاده می‌کنند ببندید.");
      } else {
        stop("راه‌اندازی میکروفون انجام نشد. دوباره تلاش کنید.");
      }
    }
  }

  const canStop = status === "active" || status === "resuming";
  return <div className="grid min-w-0 grid-cols-1 gap-3">
    {input.dropdown(next => {
      const restart = !!release.current;
      stop();
      if (restart) void start(next);
    })}
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
      <span>سطح صدای میکروفون</span>
      <span role="status" className={status === "active" ? "text-emerald-800 dark:text-emerald-300" : "text-muted"}>{status === "starting" || status === "resuming" ? "در حال آماده‌سازی میکروفون…" :
        status === "active" ? "میکروفون فعال است" : "میکروفون غیرفعال است"}</span>
    </div>
    <div role="meter" aria-label="سطح صدای میکروفون" aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={level} aria-valuetext={level.toLocaleString("fa-IR") + " درصد"} className="flex gap-1">
      {Array.from({ length: 20 }, (_, i) => <span key={i} className={`h-3 flex-1 rounded-sm ${i * 5 < level
        ? "bg-emerald-700 dark:bg-emerald-400" : "bg-slate-200 dark:bg-slate-700"}`} />)}
    </div>
    {error && <p role="alert" className="text-red-700 dark:text-red-300">{error}</p>}
    <button type="button" className={button} aria-pressed={canStop} disabled={status === "starting" || input.missing}
      onClick={() => canStop ? stop() : void start()}>
      {canStop ? "توقف آزمایش میکروفون" : error ? "تلاش دوباره برای آزمایش میکروفون" : "شروع آزمایش میکروفون"}
    </button>
    <p className="text-caption text-muted">صحبت کنید و حرکت نشانگر را ببینید. در این آزمایش صدا ضبط، پخش یا ارسال نمی‌شود.</p>
  </div>;
}

const consentLabels = {
  pending: "هنوز تصمیمی ثبت نشده است.",
  accepted: "رضایت ضبط و تحلیل ثبت شده است.",
  declined: "ادامه بدون ضبط و تحلیل ثبت شده است.",
  withdrawn: "رضایت ضبط و تحلیل لغو شده است.",
};

function ConsentDialog({ status, button, saving, error, close, submit }: {
  status: RoomState["consent_status"]; button: string; saving: boolean; error: string;
  close: () => void; submit: (accept: boolean) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [recording, setRecording] = useState(false);
  const [analysis, setAnalysis] = useState(false);
  const pending = status === "pending";
  useEffect(() => {
    const element = dialog.current!;
    const previous = document.activeElement;
    const overflow = document.body.style.overflow;
    element.showModal();
    document.body.style.overflow = "hidden";
    element.querySelector("h2")?.focus();
    return () => {
      element.close();
      document.body.style.overflow = overflow;
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  return <dialog ref={dialog} dir="rtl" aria-modal="true" aria-labelledby="consent-title"
    aria-describedby="consent-purpose consent-choice" className="dossier-dialog max-w-xl rounded-2xl text-sm dark:backdrop:bg-black/60"
    onCancel={event => { event.preventDefault(); close(); }}
    onKeyDown={event => {
      if (event.key === "Escape") { event.preventDefault(); close(); return; }
      if (event.key !== "Tab") return;
      const controls = event.currentTarget.querySelectorAll<HTMLElement>("button:enabled,input:enabled");
      const first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && (event.target === first || event.target === event.currentTarget.querySelector("h2"))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && event.target === last) {
        event.preventDefault();
        first.focus();
      }
    }}>
    <div className="space-y-3 p-4 sm:space-y-4 sm:p-6">
      <div className="flex items-start justify-between gap-2">
        <h2 id="consent-title" tabIndex={-1} className="rounded-md text-base font-semibold sm:text-heading">رضایت ضبط و تحلیل هوش مصنوعی</h2>
        <button type="button" className="min-h-11 min-w-11 rounded-xl text-2xl hover:bg-wash" aria-label="بستن پنجره رضایت" onClick={close}>×</button>
      </div>
      <div id="consent-purpose" className="space-y-2">
        <p>با رضایت شما، صدا و تصویرتان در مصاحبه برای بازبینی جلسه ضبط می‌شود. هوش مصنوعی ویژگی‌های گفتار و تصویر را برای تهیهٔ گزارش توصیفی بررسی می‌کند.</p>
        <p>این گزارش به ارزیابی مصاحبه کمک می‌کند و نباید به‌تنهایی مبنای تصمیم استخدام باشد.</p>
      </div>
      {pending && <fieldset disabled={saving} className="min-w-0 space-y-2">
        <legend className="mb-2 font-semibold">انتخاب‌های شما</legend>
        <label className="flex min-h-12 cursor-pointer items-center gap-3 rounded-xl border border-rule p-3">
          <input type="checkbox" className="h-5 w-5 shrink-0" checked={recording} onChange={event => setRecording(event.target.checked)} />
          با ضبط صدا و تصویر خودم موافقم.
        </label>
        <label className="flex min-h-12 cursor-pointer items-center gap-3 rounded-xl border border-rule p-3">
          <input type="checkbox" className="h-5 w-5 shrink-0" checked={analysis} onChange={event => setAnalysis(event.target.checked)} />
          با تحلیل صدا و تصویر خودم توسط هوش مصنوعی موافقم.
        </label>
      </fieldset>}
      <p id="consent-choice" className="rounded-xl bg-wash p-3">
        {pending ? "ورود بدون رضایت آزاد است. ثبت رضایت به تأیید هر دو گزینه نیاز دارد. «ادامه بدون ضبط» هر دو مورد را برای این جلسه رد می‌کند و امکان تغییر آن وجود ندارد." :
          status === "accepted" ? "با لغو رضایت، درخواست توقف ضبط ثبت می‌شود و دیگر نمی‌توانید برای این جلسه رضایت بدهید." : consentLabels[status]}
      </p>
      {saving && <p role="status">در حال ثبت تصمیم… بستن پنجره درخواست ارسال‌شده را لغو نمی‌کند.</p>}
      {error && <p role="alert" className="text-red-700 dark:text-red-300">{error}</p>}
      <div className="flex flex-wrap gap-2">
        {pending && <button type="button" disabled={saving || !recording || !analysis} onClick={() => submit(true)}
          className="min-h-11 rounded-xl bg-ink px-3 py-2 font-semibold text-paper disabled:opacity-50 sm:px-5">ثبت رضایت</button>}
        {(pending || status === "accepted") && <button type="button" className={button} disabled={saving} onClick={() => submit(false)}>
          {pending ? "ادامه بدون ضبط" : "لغو رضایت و توقف ضبط"}
        </button>}
        <button type="button" className={button + " sm:ms-auto"} onClick={close}>انصراف</button>
      </div>
    </div>
  </dialog>;
}

function shareRestriction(room: Room) {
  const permissions = room.localParticipant.permissions;
  if (!permissions?.canPublish || (permissions.canPublishSources.length &&
      !permissions.canPublishSources.includes(Track.sourceToProto(Track.Source.ScreenShare)))) {
    return "مجوز اشتراک صفحه برای این جلسه صادر نشده است.";
  }
  return typeof navigator.mediaDevices?.getDisplayMedia === "function" ? "" : "اشتراک صفحه در این مرورگر در دسترس نیست.";
}

function ConnectionTimer({ started }: { started: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - started) / 1000));
  const duration = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map(value => value.toLocaleString("fa-IR", { minimumIntegerDigits: 2, useGrouping: false })).join(":");
  return <span className="text-sm text-muted">مدت اتصال محلی <bdi dir="ltr" role="timer" className="font-semibold tabular-nums text-ink">{duration}</bdi></span>;
}

export default function InterviewRoomPage({ interviewId }: { interviewId: string }) {
  const [state, setState] = useState<RoomState | null>(null);
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const endRequest = useRef<symbol | null>(null);
  const [consentOpen, setConsentOpen] = useState(false);
  const [consentError, setConsentError] = useState("");
  const [savingConsent, setSavingConsent] = useState(false);
  const consentRequest = useRef<symbol | null>(null);
  const [mic, setMic] = useState(false);
  const [camera, setCamera] = useState(false);
  const [cameraState, setCameraState] = useState<"idle" | "starting" | "active" | "error">("idle");
  const [cameraError, setCameraError] = useState("");
  const [issues, setIssues] = useState<Partial<Record<Device, string>>>({});
  const [pending, setPending] = useState<Partial<Record<Device, boolean>>>({});
  const [capturing, setCapturing] = useState<Device | null>(null);
  const [blocked, setBlocked] = useState(false);
  const room = useRef<Room | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const [joining, setJoining] = useState(false);
  const [disconnected, setDisconnected] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [started, setStarted] = useState(0);
  const [, refreshTracks] = useState(0);
  const releaseRoom = useRef<() => void>(() => {});
  const focusRoom = useRef<HTMLHeadingElement>(null);
  const focusLobby = useRef<HTMLHeadingElement>(null);
  const returning = useRef(false);
  const operations = useRef(new Set<Device>());
  const captureTimer = useRef<number | undefined>(undefined);
  const roomRevision = useRef(0);
  const [subscriptionError, setSubscriptionError] = useState("");
  const [sharingBusy, setSharingBusy] = useState(false);
  const sharingRequest = useRef(false);
  const [shareError, setShareError] = useState("");
  const preview = useRef<HTMLVideoElement>(null);
  const cameraStream = useRef<MediaStream | null>(null);
  const cameraRequest = useRef(0);
  const cameraRequestActive = useRef(false);
  const mounted = useRef(true);
  const path = `/interview-rooms/${interviewId}`;
  const registry = useLobbyDevices(path, connected);
  const videoInput = useLobbyInput(registry.devices, "videoinput");
  const audioInput = useLobbyInput(registry.devices, "audioinput");

  useEffect(() => {
    if (connected) focusRoom.current?.focus();
    else if (!joining && returning.current) {
      returning.current = false;
      focusLobby.current?.focus();
    }
  }, [connected, joining]);

  useEffect(() => {
    mounted.current = true;
    let currentPath = true;
    setConnected(false);
    setBusy(false);
    setJoining(false);
    setDisconnected(false);
    setError("");
    setState(null);
    setConsentOpen(false);
    setConsentError("");
    setSavingConsent(false);
    apiRequest<RoomState>(path).then(value => { if (currentPath) setState(value); })
      .catch(() => { if (currentPath) setError("اتاق در دسترس نیست یا اجازه ورود ندارید."); });
    return () => {
      currentPath = false;
      endRequest.current = null;
      consentRequest.current = null;
      mounted.current = false;
      cameraRequest.current += 1;
      cameraRequestActive.current = false;
      cameraStream.current?.getTracks().forEach(track => { track.onended = null; track.stop(); });
      cameraStream.current = null;
      releaseRoom.current();
    };
  }, [path]);

  useEffect(() => {
    if (videoInput.missing && (cameraStream.current || cameraRequestActive.current)) {
      disableLocalCamera();
      setCameraError("دوربین انتخاب‌شده قطع شد.");
    }
  }, [videoInput.missing]);

  async function enableLocalCamera(id = videoInput.id) {
    if (cameraRequestActive.current || cameraStream.current) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraState("error");
      setCameraError("این مرورگر به دوربین دسترسی ندارد.");
      return;
    }
    const requestId = ++cameraRequest.current;
    cameraRequestActive.current = true;
    setCameraState("starting");
    setCameraError("");
    try {
      const stream = await videoInput.capture(id, () => mounted.current && requestId === cameraRequest.current);
      if (!stream) return;
      if (!mounted.current || requestId !== cameraRequest.current) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      cameraStream.current = stream;
      registry.refresh();
      stream.getTracks().forEach(track => {
        track.onended = () => {
          if (!mounted.current || requestId !== cameraRequest.current) return;
          disableLocalCamera();
          setCameraError("ارتباط با دوربین قطع شد. دوباره تلاش کنید.");
        };
      });
      if (preview.current) {
        preview.current.srcObject = stream;
        const playback = preview.current.play();
        if (playback) await playback.catch(() => undefined);
      }
      if (!mounted.current || requestId !== cameraRequest.current) return;
      setCamera(true);
      setCameraState("active");
    } catch (reason) {
      if (!mounted.current || requestId !== cameraRequest.current) return;
      const name = (reason as { name?: string } | null)?.name;
      setCameraError(name === "NotAllowedError" ? "اجازه دسترسی به دوربین داده نشد." :
        name === "NotFoundError" || name === "OverconstrainedError" ? "دوربین پیدا نشد." : "دوربین در دسترس نیست یا توسط برنامه دیگری استفاده می‌شود.");
      setCameraState("error");
    } finally {
      if (requestId === cameraRequest.current) cameraRequestActive.current = false;
    }
  }

  function disableLocalCamera() {
    cameraRequest.current += 1;
    cameraRequestActive.current = false;
    cameraStream.current?.getTracks().forEach(track => { track.onended = null; track.stop(); });
    cameraStream.current = null;
    if (preview.current) preview.current.srcObject = null;
    setCamera(false);
    setCameraState("idle");
    setCameraError("");
  }

  function updateRoom(value: RoomState) {
    roomRevision.current++;
    setState(value);
    if (!value.can_join) {
      leaveRoom(false);
      setError("این جلسه دیگر برای ورود در دسترس نیست.");
    }
  }

  useEffect(() => {
    const current = room.current;
    if (!connected || !current) return;
    let fetching = false;
    const timer = window.setInterval(async () => {
      if (fetching || room.current !== current) return;
      const revision = roomRevision.current;
      fetching = true;
      try {
        const value = await apiRequest<RoomState>(path);
        if (room.current === current && revision === roomRevision.current) updateRoom(value);
      } catch {
        if (room.current === current) setError("دریافت وضعیت تازه جلسه انجام نشد.");
      } finally { fetching = false; }
    }, 15000);
    return () => window.clearInterval(timer);
  }, [connected, path]);

  function leaveRoom(retry: boolean) {
    returning.current = true;
    releaseRoom.current();
    endRequest.current = null;
    consentRequest.current = null;
    setSavingConsent(false);
    setConnected(false);
    setJoining(false);
    setDisconnected(retry);
    setReconnecting(false);
    setBusy(false);
    setMic(false);
    setCamera(false);
    setPending({});
    setCapturing(null);
    setSharingBusy(false);
    setConsentOpen(false);
    setConsentError("");
  }

  async function join() {
    if (room.current || busy || savingConsent || !state?.can_join) return;
    disableLocalCamera();
    setBusy(true);
    setJoining(true);
    setDisconnected(false);
    setError("");
    setIssues({});
    setShareError("");
    setSubscriptionError("");
    setBlocked(false);
    let connection: Room;
    try {
      connection = new Room({ adaptiveStream: true, dynacast: true });
    } catch {
      leaveRoom(true);
      setError("ایجاد تماس در این مرورگر ممکن نشد. مرورگر را بررسی کنید.");
      return;
    }
    room.current = connection;
    const alive = () => room.current === connection;
    const playback = () => {
      if (alive()) setBlocked(connection.canPlaybackAudio === false || connection.canPlaybackVideo === false);
    };
    const sync = () => {
      if (!alive()) return;
      const local = connection.localParticipant;
      setMic(local.isMicrophoneEnabled);
      setCamera(local.isCameraEnabled);
      refreshTracks(value => value + 1);
    };
    const failed = () => { if (alive()) setSubscriptionError("دریافت رسانهٔ طرف مقابل انجام نشد. اتصال را بررسی کنید."); };
    const subscribed = () => { if (alive()) { setSubscriptionError(""); sync(); } };
    const recovering = () => { if (alive()) setReconnecting(true); };
    const recovered = () => {
      if (!alive()) return;
      setReconnecting(false);
      playback();
      sync();
    };
    const disconnectedFromRoom = () => {
      if (!alive()) return;
      leaveRoom(true);
      setError("تماس قطع شد. اتصال اینترنت را بررسی کنید و دوباره وارد شوید.");
    };
    const listeners: [RoomEvent, () => void][] = [
      [RoomEvent.AudioPlaybackStatusChanged, playback], [RoomEvent.VideoPlaybackStatusChanged, playback],
      [RoomEvent.TrackSubscribed, subscribed], [RoomEvent.TrackSubscriptionFailed, failed],
      [RoomEvent.Reconnecting, recovering], [RoomEvent.SignalReconnecting, recovering],
      [RoomEvent.Reconnected, recovered], [RoomEvent.Disconnected, disconnectedFromRoom],
    ];
    for (const event of [RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected,
      RoomEvent.TrackUnsubscribed, RoomEvent.TrackPublished, RoomEvent.TrackUnpublished,
      RoomEvent.TrackMuted, RoomEvent.TrackUnmuted, RoomEvent.LocalTrackPublished,
      RoomEvent.LocalTrackUnpublished, RoomEvent.ParticipantPermissionsChanged, RoomEvent.ParticipantNameChanged]) {
      listeners.push([event, sync]);
    }
    for (const [event, handler] of listeners) connection.on(event, handler);
    releaseRoom.current = () => {
      if (!alive()) return;
      room.current = null;
      releaseRoom.current = () => {};
      roomRevision.current++;
      for (const [event, handler] of listeners) connection.off(event, handler);
      const channel = socket.current;
      socket.current = null;
      if (channel) {
        channel.onclose = channel.onmessage = channel.onopen = null;
        channel.close();
      }
      window.clearTimeout(captureTimer.current);
      operations.current.clear();
      sharingRequest.current = false;
      void Promise.resolve(connection.disconnect(true)).catch(() => undefined);
    };
    let response: JoinResponse | undefined;
    try {
      response = await apiRequest<JoinResponse>(`${path}/join`, { method: "POST" });
      if (!alive()) return;
      if (!response.state.can_join) {
        updateRoom(response.state);
        return;
      }
      await connection.connect(response.server_url, response.token);
      if (!alive()) { await connection.disconnect(true); return; }
      setState(response.state);
      setStarted(Date.now());
      setConnected(true);
      sync();
      playback();
    } catch {
      if (alive()) {
        leaveRoom(true);
        setError(response ? "اتصال به سرور تماس برقرار نشد. شبکه را بررسی کنید و دوباره وارد شوید." : "درخواست ورود به اتاق تأیید نشد. وضعیت جلسه و حساب را بررسی کنید.");
      }
      return;
    } finally { if (alive()) { setBusy(false); setJoining(false); } }
    try {
      const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
      const url = new URL(`${base}${path}/events`, window.location.origin);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const channel = new WebSocket(url);
      socket.current = channel;
      const roomToken = response.token;
      channel.onopen = () => { if (alive()) channel.send(JSON.stringify({ access_token: getToken(), room_token: roomToken })); };
      channel.onmessage = event => {
        if (!alive()) return;
        try { updateRoom(JSON.parse(event.data) as RoomState); } catch { setError("وضعیت جلسه دریافت نشد."); }
      };
      channel.onclose = () => { if (alive()) setError("ارتباط کنترل جلسه قطع شد. وضعیت جلسه هر ۱۵ ثانیه بررسی می‌شود."); };
    } catch {
      setError("وضعیت جلسه هر ۱۵ ثانیه بررسی می‌شود.");
    }
  }

  async function consent(accept: boolean) {
    if (!state || state.role !== "candidate" || consentRequest.current || busy) return;
    if (state.consent_status !== "pending" && (accept || state.consent_status !== "accepted")) return;
    const request = Symbol();
    consentRequest.current = request;
    setSavingConsent(true);
    setConsentError("");
    try {
      const updated = await apiRequest<RoomState>(`${path}/consent`, { method: "POST", body: JSON.stringify({
        recording: accept, ai_analysis: accept, version: state.consent_version,
      }) });
      if (consentRequest.current !== request) return;
      roomRevision.current++;
      setState(updated);
      setConsentOpen(false);
    } catch {
      if (consentRequest.current !== request) return;
      const message = "ثبت تصمیم تأیید نشد. اتصال و وضعیت جلسه را بررسی کنید و دوباره تلاش کنید.";
      setConsentError(message);
    } finally {
      if (consentRequest.current === request) {
        consentRequest.current = null;
        setSavingConsent(false);
      }
    }
  }

  async function toggle(kind: Device) {
    const current = room.current;
    if (!current || operations.current.has(kind)) return;
    operations.current.add(kind);
    const enable = !(kind === "mic" ? mic : camera);
    if (enable && reconnecting) { operations.current.delete(kind); return; }
    const id = kind === "mic" ? audioInput.id : videoInput.id;
    const selection = id ? { deviceId: { exact: id } } : undefined;
    setPending(prev => ({ ...prev, [kind]: true }));
    setIssues(prev => ({ ...prev, [kind]: undefined }));
    let sending = false;
    let expired = false;
    try {
      const participant = current.localParticipant;
      const source = kind === "mic" ? Track.Source.Microphone : Track.Source.Camera;
      if (touchDevice() && enable && !participant.getTrackPublication(source)?.track) {
        if (!navigator.mediaDevices?.getUserMedia) {
          setIssues(prev => ({ ...prev, [kind]: "این مرورگر امکان دریافت رسانه ندارد. لینک را در Chrome یا Safari باز کنید." }));
          return;
        }
        setCapturing(kind);
        const timer = window.setTimeout(() => {
          expired = true;
          if (room.current !== current) return;
          operations.current.delete(kind);
          setCapturing(null);
          setPending(prev => ({ ...prev, [kind]: false }));
          setIssues(prev => ({ ...prev, [kind]: "گوشی به درخواست دسترسی پاسخ نداد. مجوز سایت و برنامهٔ مرورگر را بررسی کنید و دوباره بزنید." }));
        }, 30000);
        captureTimer.current = timer;
        const tracks = await participant.createTracks({
          audio: kind === "mic" ? selection ?? true : false,
          video: kind === "camera" ? selection ?? { facingMode: "user" } : false,
        }).catch(reason => {
          if (expired) return [];
          throw reason;
        }).finally(() => {
          window.clearTimeout(timer);
          if (!expired && room.current === current) setCapturing(null);
        });
        if (expired || room.current !== current) {
          tracks.forEach(track => track.stop());
          return;
        }
        const track = tracks.find(item => item.source === source);
        tracks.filter(item => item !== track).forEach(item => item.stop());
        if (!track) throw new DOMException("", "NotFoundError");
        sending = true;
        try {
          await participant.publishTrack(track, { source });
          if (room.current !== current) track.stop();
        } catch (reason) {
          track.stop();
          throw reason;
        }
      } else {
        const publication = kind === "mic" ? await participant.setMicrophoneEnabled(enable, selection)
          : await participant.setCameraEnabled(enable, selection);
        if (room.current !== current) {
          publication?.track?.stop();
          return;
        }
      }
      if (room.current !== current) return;
      setMic(participant.isMicrophoneEnabled);
      setCamera(participant.isCameraEnabled);
      refreshTracks(value => value + 1);
      setIssues(prev => ({ ...prev, [kind]: undefined }));
    } catch (reason) {
      const message = sending ? `دسترسی به ${kind === "mic" ? "میکروفون" : "دوربین"} برقرار شد ولی ارسال به سرور ناموفق بود.`
        : enable ? await deviceMessage(kind, reason) : "قطع رسانه انجام نشد. برای توقف ارسال از اتاق خارج شوید.";
      if (room.current === current) setIssues(prev => ({ ...prev, [kind]: message }));
    } finally {
      if (!expired && room.current === current) {
        operations.current.delete(kind);
        setPending(prev => ({ ...prev, [kind]: false }));
      }
    }
  }

  async function playRemote() {
    const current = room.current;
    if (!current) return;
    try {
      await Promise.all([current.startAudio(), current.startVideo()]);
      if (current === room.current) setBlocked(!current.canPlaybackAudio || !current.canPlaybackVideo);
    } catch { if (current === room.current) setError("پخش مسدود است. مجوز پخش مرورگر را بررسی کنید."); }
  }

  async function toggleShare() {
    const current = room.current;
    if (!current || sharingRequest.current) return;
    const participant = current.localParticipant;
    const enable = !participant.isScreenShareEnabled;
    if (enable && (reconnecting || shareRestriction(current))) return;
    sharingRequest.current = true;
    setSharingBusy(true);
    setShareError("");
    try {
      const publication = await participant.setScreenShareEnabled(enable, { audio: false });
      if (current !== room.current) {
        publication?.track?.stop();
        return;
      }
      refreshTracks(value => value + 1);
    } catch (reason) {
      if (current !== room.current) return;
      const name = (reason as { name?: string } | null)?.name;
      setShareError(!enable ? "توقف اشتراک انجام نشد. از کنترل مرورگر برای توقف استفاده کنید." :
        name === "NotAllowedError" || name === "AbortError" ? "انتخاب صفحه لغو شد یا مجوز داده نشد." :
          "انتشار صفحه انجام نشد. مجوز و اتصال را بررسی کنید.");
    } finally {
      if (current === room.current) {
        sharingRequest.current = false;
        setSharingBusy(false);
      }
    }
  }

  async function end() {
    if (endRequest.current || busy || state?.role !== "interviewer" || !state.can_join ||
        !window.confirm("جلسه برای همه پایان یابد؟ پس از پایان، ورود دوباره ممکن نیست.")) return;
    const current = room.current;
    const revision = Symbol();
    endRequest.current = revision;
    setBusy(true);
    try {
      const updated = await apiRequest<RoomState>(`${path}/end`, { method: "POST" });
      if (room.current !== current || endRequest.current !== revision) return;
      setState(updated);
      leaveRoom(false);
    } catch {
      if (endRequest.current === revision) setError("پایان جلسه ثبت نشد.");
    } finally {
      if (endRequest.current === revision) {
        endRequest.current = null;
        setBusy(false);
      }
    }
  }

  const session = connected ? room.current : null;
  const [noFrames, setNoFrames] = useState(false);
  const publishedCamera = session?.localParticipant.getTrackPublication(Track.Source.Camera)?.track;
  useEffect(() => {
    setNoFrames(false);
    if (!camera || reconnecting || !publishedCamera?.getRTCStatsReport) return;
    let active = true;
    let timer: number;
    async function check() {
      try {
        const stats = await publishedCamera?.getRTCStatsReport();
        let sent = false, measured = false;
        stats?.forEach(row => {
          if (row.type === "outbound-rtp" && Number.isFinite(row.framesSent)) {
            measured = true;
            if (row.framesSent > 0) sent = true;
          }
        });
        if (!active || !measured) return;
        setNoFrames(!sent);
        if (!sent) timer = window.setTimeout(check, 5000);
      } catch { /* مرورگر ممکن است آمار ارسال را ارائه نکند. */ }
    }
    timer = window.setTimeout(check, 6000);
    return () => { active = false; window.clearTimeout(timer); };
  }, [camera, publishedCamera, reconnecting]);

  async function resetCamera() {
    if (!session || !publishedCamera || operations.current.has("camera")) return;
    operations.current.add("camera");
    setPending(prev => ({ ...prev, camera: true }));
    try {
      await session.localParticipant.unpublishTrack(publishedCamera, true);
      if (session !== room.current) return;
      videoInput.reset();
      setCamera(false);
      setIssues(prev => ({ ...prev, camera: "دوربین قبلی متوقف شد. برای استفاده از دوربین پیش‌فرض، آن را روشن کنید." }));
    } catch {
      if (session === room.current) setIssues(prev => ({ ...prev, camera: "توقف دوربین انجام نشد. از اتاق خارج شوید." }));
    } finally {
      if (session === room.current) {
        operations.current.delete("camera");
        setPending(prev => ({ ...prev, camera: false }));
      }
    }
  }
  const sharing = !!session?.localParticipant.isScreenShareEnabled;
  const restriction = session && !sharing ? shareRestriction(session) : "";
  const button = connected ? "min-h-12 rounded-xl border border-slate-400 px-4 py-2 text-sm font-medium hover:bg-wash aria-pressed:bg-ink aria-pressed:text-paper disabled:opacity-60" :
    "inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-slate-400 px-4 py-2 text-center text-sm font-medium hover:bg-wash disabled:cursor-not-allowed disabled:opacity-60 dark:border-slate-500 dark:hover:bg-slate-700";
  const recordingStatus = <p role="status" aria-live="polite" className={state?.recording_status === "recording"
    ? "rounded-lg bg-red-100 px-3 py-1 text-sm font-bold text-red-800 dark:bg-red-950 dark:text-red-200" : "text-sm text-muted"}>
      وضعیت ضبط {state?.recording_status === "recording" ? "در حال ضبط" :
      state?.recording_status === "ready" ? "فایل‌ها آماده‌اند" : state?.recording_status === "starting" ? "در انتظار آماده‌شدن ضبط" :
      state?.recording_status === "stopping" ? "در حال توقف" : state?.recording_status === "finalizing" ? "در حال نهایی‌سازی فایل‌ها" :
      state?.recording_status === "unavailable" ? "ضبط در دسترس نیست" : "غیرفعال"}</p>;
  const consentDetails = <>
    {!connected && <p>ضبط صدا و تصویر شما و ارسال برای تحلیل، به رضایت صریح شما نیاز دارد. مصاحبه بدون رضایت ضبط نیز امکان‌پذیر است.</p>}
    {error && <p role="alert">{error}</p>}
    {!connected && recordingStatus}
    {state && <div role="group" aria-label="رضایت اختیاری ضبط و تحلیل" className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="font-semibold">رضایت اختیاری ضبط و تحلیل</h2>
        <p role="status" aria-live="polite">{savingConsent ? "در حال ثبت تصمیم…" : consentLabels[state.consent_status]}</p>
        {!consentOpen && consentError && <p role="alert" className="text-red-700 dark:text-red-300">{consentError}</p>}
      </div>
      {state.role === "candidate" && <>
        <button type="button" className={button} aria-haspopup="dialog" disabled={busy}
          onClick={event => { event.currentTarget.focus(); setConsentOpen(true); }}>
          {state.consent_status === "pending" ? "بررسی و ثبت تصمیم" : "مشاهدهٔ جزئیات رضایت"}
        </button>
        {consentOpen && <ConsentDialog status={state.consent_status} button={button} saving={savingConsent}
          error={consentError} close={() => setConsentOpen(false)} submit={consent} />}
      </>}
    </div>}
  </>;
  const video = <video id="room-preview" data-testid="camera-preview-video" ref={preview} hidden={!camera}
    autoPlay muted playsInline aria-label="پیش‌نمایش دوربین خودتان" className="absolute inset-0 h-full w-full object-contain" />;
  return <section dir="rtl" className={connected ?
    "mx-auto w-full max-w-[1440px] space-y-4 px-3 py-5 text-ink [overflow-wrap:anywhere] sm:px-7" :
    "mx-auto w-full min-w-0 max-w-6xl space-y-5 px-4 py-6 text-ink [overflow-wrap:anywhere] sm:px-8 lg:py-10"}>
    {session && state ? <>
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-rule pb-4">
        <div>
          <h1 ref={focusRoom} tabIndex={-1} className="rounded-md text-heading">اتاق مصاحبه · {state.role === "candidate" ? "کارجو" : "مصاحبه‌کننده"}</h1>
          <p role="status" className={reconnecting ? "text-amber-800 dark:text-amber-300" : "text-emerald-800 dark:text-emerald-300"}>
            {reconnecting ? "ارتباط موقتاً قطع شده است. در حال اتصال مجدد…" : "به جلسه متصل هستید."}
          </p>
        </div>
        {recordingStatus}
        <ConnectionTimer started={started} />
      </header>
      <InterviewStage room={session} role={state.role} />
      {subscriptionError && <p role="alert">{subscriptionError}</p>}
      {blocked && <button className={button} onClick={() => void playRemote()}>پخش صدا و تصویر طرف مقابل</button>}
    </> : joining ? <div role="status" className="rounded-2xl bg-wash p-6 text-center">در حال اتصال به اتاق مصاحبه…</div> : <>
      {disconnected && <p role="status" className="rounded-xl bg-wash p-3">اتصال برقرار نیست. با ورود دوباره، مجوز تازه دریافت می‌شود.</p>}
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 ref={focusLobby} tabIndex={-1} className="text-2xl font-semibold sm:text-display">آمادگی برای مصاحبه</h1>
          <p className="text-sm text-muted">پیش از ورود به جلسه، تصویر، صدا و اتصال خود را بررسی کنید.</p>
        </div>
        <p role="status" className="rounded-xl bg-wash px-3 py-2 text-sm">
          {!state ? error ? "اطلاعات جلسه در دسترس نیست" : "در حال دریافت اطلاعات جلسه…" : <>
            {state.role === "candidate" ? "کارجو" : "مصاحبه‌کننده"} · {state.can_join ? "ورود به جلسه مجاز است" : "ورود به جلسه فعلاً امکان‌پذیر نیست"}
          </>}
        </p>
      </header>
      <section aria-label="تنظیمات صدا و تصویر" className="grid min-w-0 grid-cols-1 items-start gap-5 rounded-2xl border border-rule bg-[var(--surface)] p-4 sm:p-5 lg:grid-cols-[minmax(0,1.55fr)_minmax(0,1fr)] lg:gap-7 lg:p-6">
        <div className="grid min-w-0 grid-cols-1 gap-3">
          <div className="relative grid aspect-video min-w-0 place-items-center overflow-hidden rounded-xl bg-slate-900 text-slate-100 dark:bg-slate-950">
            {video}
            {!camera && <div role="status" className="grid justify-items-center gap-2 p-2 text-center text-sm">
              <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" className="h-9 w-9 text-slate-300 sm:h-12 sm:w-12">
                <path d="M3 3l18 18M8 5h6a2 2 0 0 1 2 2v3l6-3v10l-3-1.5M16 16v1a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2" />
              </svg>
              {cameraState === "starting" ? "در حال آماده‌سازی دوربین..." : "دوربین خاموش است"}
            </div>}
          </div>
          {cameraError && <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">{cameraError}</p>}
          <button data-testid="camera-preview-toggle" className={button + " sm:justify-self-center"} type="button"
            aria-controls="room-preview" aria-pressed={camera} disabled={busy || cameraState === "starting" || videoInput.missing}
            onClick={() => camera ? disableLocalCamera() : void enableLocalCamera()}>
            {camera ? "خاموش‌کردن پیش‌نمایش دوربین" : "فعال‌کردن پیش‌نمایش دوربین"}
          </button>
        </div>
        <div className="grid min-w-0 grid-cols-1 gap-4">
          {registry.loading && <p role="status">در حال دریافت فهرست دستگاه‌ها…</p>}
          {registry.error && <p className="text-sm text-amber-800 dark:text-amber-200" role="status">{registry.error} {typeof navigator.mediaDevices?.enumerateDevices === "function" &&
            <button type="button" className="underline" onClick={registry.refresh}>دریافت دوبارهٔ فهرست</button>}</p>}
          {videoInput.dropdown(next => {
            const restart = !!cameraStream.current || cameraRequestActive.current;
            disableLocalCamera();
            if (restart) void enableLocalCamera(next);
          })}
          <LobbyMicrophone key={interviewId} button={button} input={audioInput} refresh={registry.refresh} />
        </div>
      </section>
      <LobbyNetwork key={interviewId} button={button} />
    </>}
    {session && state ? <>
      <div role="status" className="space-y-1 text-sm">
        {capturing && <p>در انتظار مجوز {capturing === "mic" ? "میکروفون" : "دوربین"} از گوشی…</p>}
        {!capturing && (pending.mic || pending.camera) && <p>در حال تغییر وضعیت ارسال رسانه…</p>}
        {sharingBusy && <p>در حال تغییر وضعیت اشتراک صفحه…</p>}
        {sharing && <p className="font-semibold text-emerald-800 dark:text-emerald-300">صفحهٔ شما در حال اشتراک است.</p>}
        {restriction && <p id="share-restriction" className="text-muted">{restriction}</p>}
      </div>
      {noFrames && camera && <div role="alert" className="rounded-xl bg-wash p-3 text-red-800 dark:text-red-300">
        هنوز تصویری از دوربین ارسال نشده است. اتصال و دوربین را بررسی کنید.
        {videoInput.id && <button className={button} disabled={pending.camera || reconnecting}
          onClick={() => void resetCamera()}>توقف و انتخاب دوربین پیش‌فرض</button>}
      </div>}
      {(issues.mic || issues.camera || shareError) && <div role="alert" className="rounded-xl bg-wash p-3 text-red-700 dark:text-red-300">
        {issues.mic && <p>{issues.mic}</p>}{issues.camera && <p>{issues.camera}</p>}{shareError && <p>{shareError}</p>}
      </div>}
      <div className="rounded-2xl border border-rule bg-[var(--surface)] p-4 text-sm">
        {consentDetails}
      </div>
      <div role="group" aria-label="کنترل‌های تماس" className="grid grid-cols-2 gap-2 border-t border-rule bg-paper py-3 sm:flex sm:flex-wrap sm:justify-center">
        <button className={button} disabled={pending.mic || (!mic && (reconnecting || !!capturing))} aria-pressed={mic} onClick={() => void toggle("mic")}>{mic ? "قطع میکروفون" : "روشن‌کردن میکروفون"}</button>
        <button className={button} disabled={pending.camera || (!camera && (reconnecting || !!capturing))} aria-pressed={camera} onClick={() => void toggle("camera")}>{camera ? "قطع دوربین" : "روشن‌کردن دوربین"}</button>
        <button className={button} disabled={!!restriction || sharingBusy || (reconnecting && !sharing)} aria-pressed={sharing}
          aria-describedby={restriction ? "share-restriction" : undefined} onClick={() => void toggleShare()}>
          {sharing ? "توقف اشتراک صفحه" : "اشتراک صفحه"}
        </button>
        <button className="min-h-12 rounded-xl bg-red-700 px-4 py-2 text-sm font-medium text-white hover:bg-red-800"
          onClick={() => { if (window.confirm("از اتاق خارج شوید؟ جلسه برای دیگران ادامه پیدا می‌کند.")) { setError(""); leaveRoom(false); } }}>خروج از اتاق</button>
        {state.role === "interviewer" && <button className={button + " col-span-2"} disabled={busy || !state.can_join} onClick={() => void end()}>پایان جلسه برای همه</button>}
      </div>
    </> : !joining && <>
      <div className="space-y-3 rounded-2xl border border-rule bg-[var(--surface)] p-4 text-sm sm:p-5">{consentDetails}</div>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <button className="min-h-12 rounded-xl bg-slate-900 px-7 py-3 font-semibold text-white hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-60 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
          disabled={busy || savingConsent || !state?.can_join} onClick={() => void join()}>{disconnected ? "تلاش دوباره برای ورود" : "ورود به جلسه"}</button>
        {state?.role === "interviewer" && <button className={button} disabled={busy || !state.can_join} onClick={() => void end()}>پایان جلسه برای همه</button>}
        <a href="/" className={button}>بازگشت به داشبورد</a>
      </div>
    </>}
  </section>;
}
