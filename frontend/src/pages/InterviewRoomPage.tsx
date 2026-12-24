import { useEffect, useRef, useState } from "react";
import { Room, RoomEvent, Track } from "livekit-client";
import { apiRequest } from "../services/apiClient";
import { getToken } from "../services/tokenStorage";

interface RoomState {
  role: "candidate" | "interviewer";
  consent_version: string;
  consent_status: string;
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

export default function InterviewRoomPage({ interviewId }: { interviewId: string }) {
  const [state, setState] = useState<RoomState | null>(null);
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [recordingConsent, setRecordingConsent] = useState(false);
  const [analysisConsent, setAnalysisConsent] = useState(false);
  const [mic, setMic] = useState(false);
  const [camera, setCamera] = useState(false);
  const [issues, setIssues] = useState<Partial<Record<Device, string>>>({});
  const [pending, setPending] = useState<Partial<Record<Device, boolean>>>({});
  const [capturing, setCapturing] = useState<Device | null>(null);
  const [blocked, setBlocked] = useState(false);
  const room = useRef<Room | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const media = useRef<HTMLDivElement>(null);
  const preview = useRef<HTMLVideoElement>(null);
  const mounted = useRef(true);
  const path = `/interview-rooms/${interviewId}`;

  useEffect(() => {
    mounted.current = true;
    apiRequest<RoomState>(path).then(value => { if (mounted.current) setState(value); })
      .catch(() => { if (mounted.current) setError("اتاق در دسترس نیست یا اجازه ورود ندارید."); });
    return () => {
      mounted.current = false;
      const current = room.current;
      room.current = null;
      socket.current?.close();
      void current?.disconnect();
    };
  }, [path]);

  useEffect(() => {
    if (!connected) return;
    const timer = window.setInterval(() => {
      apiRequest<RoomState>(path).then(value => {
        if (!mounted.current) return;
        setState(value);
        if (!value.can_join) { socket.current?.close(); void room.current?.disconnect(); }
      }).catch(() => { if (mounted.current) setError("دریافت وضعیت تازه جلسه انجام نشد."); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [connected, path]);

  async function join() {
    setBusy(true);
    setError("");
    setMic(false);
    setCamera(false);
    setIssues({});
    setPending({});
    setCapturing(null);
    setBlocked(false);
    const connection = new Room({ adaptiveStream: true, dynacast: true });
    room.current = connection;
    const playback = () => {
      if (room.current === connection) setBlocked(!connection.canPlaybackAudio || !connection.canPlaybackVideo);
    };
    connection.on(RoomEvent.AudioPlaybackStatusChanged, playback);
    connection.on(RoomEvent.VideoPlaybackStatusChanged, playback);
    connection.on(RoomEvent.TrackSubscribed, track => {
      if (room.current !== connection) return;
      const element = track.attach();
      if (element instanceof HTMLVideoElement) {
        element.playsInline = true;
        element.className = "w-full rounded-lg";
      }
      media.current?.appendChild(element);
    });
    connection.on(RoomEvent.TrackUnsubscribed, track => track.detach().forEach(element => element.remove()));
    connection.on(RoomEvent.Disconnected, () => {
      if (room.current !== connection) return;
      room.current = null;
      socket.current?.close();
      media.current?.replaceChildren();
      if (preview.current) preview.current.srcObject = null;
      setConnected(false);
    });
    let response: JoinResponse | undefined;
    try {
      response = await apiRequest<JoinResponse>(`${path}/join`, { method: "POST" });
      if (room.current !== connection) return;
      await connection.connect(response.server_url, response.token);
      if (room.current !== connection) { await connection.disconnect(); return; }
      setState(response.state);
      setConnected(true);
    } catch {
      if (room.current === connection) {
        setError(response ? "اتصال به سرور تماس برقرار نشد. شبکه را بررسی کنید و دوباره وارد شوید." : "درخواست ورود به اتاق تأیید نشد. وضعیت جلسه و حساب را بررسی کنید.");
        await connection.disconnect();
      }
      return;
    } finally { if (mounted.current) setBusy(false); }
    try {
      const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
      const url = new URL(`${base}${path}/events`, window.location.origin);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const channel = new WebSocket(url);
      socket.current = channel;
      const roomToken = response.token;
      channel.onopen = () => channel.send(JSON.stringify({ access_token: getToken(), room_token: roomToken }));
      channel.onmessage = event => {
        try { setState(JSON.parse(event.data) as RoomState); } catch { setError("وضعیت جلسه دریافت نشد."); }
      };
      channel.onclose = () => { if (room.current === connection && connection.state === "connected") setError("ارتباط کنترل جلسه قطع شد. وضعیت جلسه هر ۱۵ ثانیه بررسی می‌شود."); };
    } catch {
      setError("وضعیت جلسه هر ۱۵ ثانیه بررسی می‌شود.");
    }
    // روی گوشی هر درخواست مجوز مستقیماً از لمس دکمهٔ همان دستگاه آغاز می‌شود.
    if (!touchDevice()) await Promise.all([toggle("mic", connection), toggle("camera", connection)]);
  }

  async function consent(accept: boolean) {
    setBusy(true);
    try {
      setState(await apiRequest<RoomState>(`${path}/consent`, { method: "POST", body: JSON.stringify({
        recording: accept && recordingConsent, ai_analysis: accept && analysisConsent, version: state?.consent_version,
      }) }));
    } catch { setError("ثبت رضایت انجام نشد. دوباره تلاش کنید."); }
    finally { setBusy(false); }
  }

  async function toggle(kind: Device, initial?: Room) {
    const current = initial ?? room.current;
    if (!current) return;
    const enable = !!initial || !(kind === "mic" ? mic : camera);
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
          setCapturing(null);
          setPending(prev => ({ ...prev, [kind]: false }));
          setIssues(prev => ({ ...prev, [kind]: "گوشی به درخواست دسترسی پاسخ نداد. مجوز سایت و برنامهٔ مرورگر را بررسی کنید و دوباره بزنید." }));
        }, 30000);
        const tracks = await participant.createTracks({
          audio: kind === "mic", video: kind === "camera" ? { facingMode: "user" } : false,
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
      } else if (kind === "mic") await participant.setMicrophoneEnabled(enable);
      else await participant.setCameraEnabled(enable);
      if (room.current !== current) {
        await current.disconnect();
        return;
      }
      if (kind === "mic") setMic(enable);
      else {
        setCamera(enable);
        if (preview.current && enable) participant.getTrackPublication(Track.Source.Camera)?.track?.attach(preview.current);
        else if (preview.current) preview.current.srcObject = null;
      }
      setIssues(prev => ({ ...prev, [kind]: undefined }));
    } catch (reason) {
      const message = sending ? `دسترسی به ${kind === "mic" ? "میکروفون" : "دوربین"} برقرار شد ولی ارسال به سرور ناموفق بود.`
        : enable ? await deviceMessage(kind, reason) : "قطع رسانه انجام نشد. برای توقف ارسال از اتاق خارج شوید.";
      if (room.current === current) setIssues(prev => ({ ...prev, [kind]: message }));
    } finally {
      if (!expired && room.current === current) setPending(prev => ({ ...prev, [kind]: false }));
    }
  }

  async function playRemote() {
    const current = room.current;
    if (!current) return;
    try {
      await Promise.all([current.startAudio(), current.startVideo()]);
      if (current === room.current) setBlocked(!current.canPlaybackAudio || !current.canPlaybackVideo);
    } catch { setError("پخش مسدود است. مجوز پخش مرورگر را بررسی کنید."); }
  }

  async function end() {
    setBusy(true);
    try {
      setState(await apiRequest<RoomState>(`${path}/end`, { method: "POST" }));
      socket.current?.close();
      await room.current?.disconnect();
    } catch { setError("پایان جلسه ثبت نشد."); }
    finally { setBusy(false); }
  }

  const button = "rounded border border-slate-400 px-4 py-2 disabled:opacity-50 focus-visible:outline focus-visible:outline-2";
  return <section dir="rtl" className="mx-auto max-w-6xl space-y-5 px-4 py-8 text-slate-800 dark:text-slate-100">
    <h1 className="text-xl font-bold">اتاق مصاحبه</h1>
    <p>ضبط صدا و تصویر شما و ارسال برای تحلیل، به رضایت صریح شما نیاز دارد. مصاحبه بدون رضایت ضبط نیز امکان‌پذیر است.</p>
    {error && <p role="alert">{error}</p>}
    <p role="status" aria-live="polite">وضعیت ضبط {state?.recording_status === "recording" ? "در حال ضبط" :
      state?.recording_status === "ready" ? "فایل‌ها آماده‌اند" : state?.recording_status === "starting" ? "در انتظار آماده‌شدن ضبط" :
      state?.recording_status === "stopping" ? "در حال توقف" : state?.recording_status === "finalizing" ? "در حال نهایی‌سازی فایل‌ها" :
      state?.recording_status === "unavailable" ? "ضبط در دسترس نیست" : "غیرفعال"}</p>
    {state?.role === "candidate" && state.consent_status === "pending" && <fieldset className="space-y-3 border-y border-slate-400 py-4">
      <legend>رضایت اختیاری ضبط و تحلیل</legend>
      <label className="block"><input type="checkbox" checked={recordingConsent} onChange={event => setRecordingConsent(event.target.checked)} /> با ذخیره رمز‌شده صدا و تصویر خودم موافقم.</label>
      <label className="block"><input type="checkbox" checked={analysisConsent} onChange={event => setAnalysisConsent(event.target.checked)} /> با ارسال فایل‌های خودم برای تحلیل هوش مصنوعی موافقم.</label>
      <div className="flex flex-wrap gap-3"><button className={button} disabled={busy || !recordingConsent || !analysisConsent} onClick={() => void consent(true)}>ثبت رضایت</button>
        <button className={button} disabled={busy} onClick={() => void consent(false)}>ادامه بدون ضبط</button></div>
    </fieldset>}
    {state?.role === "candidate" && state.consent_status === "accepted" && <button className={button} disabled={busy} onClick={() => void consent(false)}>لغو رضایت و توقف ضبط</button>}
    {connected && <div role="status">به جلسه متصل هستید.
      {touchDevice() && !mic && !camera && !capturing && !pending.mic && !pending.camera && <p>برای ارسال صدا و تصویر، دکمه‌های روشن‌کردن میکروفون و دوربین را جداگانه بزنید.</p>}
      {capturing && <p>در انتظار مجوز {capturing === "mic" ? "میکروفون" : "دوربین"} از گوشی…</p>}
      {touchDevice() && !capturing && (pending.mic || pending.camera) && <p>در حال تغییر وضعیت ارسال رسانه به سرور…</p>}
      {issues.mic && <p>{issues.mic}</p>}{issues.camera && <p>{issues.camera}</p>}
    </div>}
    {connected && blocked && <button className={button} onClick={() => void playRemote()}>پخش صدا و تصویر طرف مقابل</button>}
    <div className="flex flex-wrap gap-3">
      {!connected ? <button className={button} disabled={busy || !state?.can_join} onClick={() => void join()}>ورود به جلسه</button> : <>
        <button className={button} disabled={pending.mic || (!mic && !!capturing)} aria-pressed={mic} onClick={() => void toggle("mic")}>{mic ? "قطع میکروفون" : "روشن‌کردن میکروفون"}</button>
        <button className={button} disabled={pending.camera || (!camera && !!capturing)} aria-pressed={camera} onClick={() => void toggle("camera")}>{camera ? "قطع دوربین" : "روشن‌کردن دوربین"}</button>
        <button className={button} onClick={() => { socket.current?.close(); void room.current?.disconnect(); }}>خروج از اتاق</button>
      </>}
      {state?.role === "interviewer" && <button className={button} disabled={busy || !state.can_join} onClick={() => void end()}>پایان جلسه برای همه</button>}
      <a href="/" className={button}>بازگشت به داشبورد</a>
    </div>
    <div className="grid gap-4 md:grid-cols-2"><div ref={media} aria-label="رسانه مصاحبه‌کننده یا کارجو" /><video ref={preview} hidden={!connected || !camera} autoPlay muted playsInline aria-label="تصویر خودتان" className="w-full rounded-lg bg-slate-900" /></div>
  </section>;
}
