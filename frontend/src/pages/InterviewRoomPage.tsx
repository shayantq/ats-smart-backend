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

export default function InterviewRoomPage({ interviewId }: { interviewId: string }) {
  const [state, setState] = useState<RoomState | null>(null);
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [recordingConsent, setRecordingConsent] = useState(false);
  const [analysisConsent, setAnalysisConsent] = useState(false);
  const [mic, setMic] = useState(true);
  const [camera, setCamera] = useState(true);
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
      socket.current?.close();
      void room.current?.disconnect();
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
    const connection = new Room({ adaptiveStream: true, dynacast: true });
    room.current = connection;
    connection.on(RoomEvent.TrackSubscribed, track => {
      const element = track.attach();
      if (element instanceof HTMLVideoElement) element.className = "w-full rounded-lg";
      media.current?.appendChild(element);
    });
    connection.on(RoomEvent.TrackUnsubscribed, track => track.detach().forEach(element => element.remove()));
    connection.on(RoomEvent.Disconnected, () => { if (mounted.current) setConnected(false); });
    try {
      const response = await apiRequest<JoinResponse>(`${path}/join`, { method: "POST" });
      if (!mounted.current) return;
      await connection.connect(response.server_url, response.token);
      if (!mounted.current) { await connection.disconnect(); return; }
      setState(response.state);
      setConnected(true);
      const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
      const url = new URL(`${base}${path}/events`, window.location.origin);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const channel = new WebSocket(url);
      socket.current = channel;
      channel.onopen = () => channel.send(JSON.stringify({ access_token: getToken(), room_token: response.token }));
      channel.onmessage = event => {
        try { setState(JSON.parse(event.data) as RoomState); } catch { setError("وضعیت جلسه دریافت نشد."); }
      };
      channel.onclose = () => { if (mounted.current && connection.state === "connected") setError("ارتباط کنترل جلسه قطع شد. برای دریافت وضعیت تازه دوباره وارد اتاق شوید."); };
      await connection.localParticipant.setMicrophoneEnabled(true);
      if (!mounted.current) { await connection.disconnect(); return; }
      await connection.localParticipant.setCameraEnabled(true);
      if (!mounted.current) { await connection.disconnect(); return; }
      const video = connection.localParticipant.getTrackPublication(Track.Source.Camera)?.track;
      if (video && preview.current) video.attach(preview.current);
    } catch {
      await connection.disconnect();
      socket.current?.close();
      setError("اتصال یا دسترسی به دوربین و میکروفون برقرار نشد.");
    } finally { setBusy(false); }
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

  async function toggle(kind: "mic" | "camera") {
    try {
      if (kind === "mic") { await room.current?.localParticipant.setMicrophoneEnabled(!mic); setMic(!mic); }
      else { await room.current?.localParticipant.setCameraEnabled(!camera); setCamera(!camera); }
    } catch { setError("تغییر وضعیت رسانه انجام نشد."); }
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
    <div className="grid gap-4 md:grid-cols-2"><video ref={preview} autoPlay muted playsInline aria-label="تصویر خودتان" className="w-full rounded-lg bg-slate-900" /><div ref={media} aria-label="رسانه مصاحبه‌کننده یا کارجو" /></div>
    <div className="flex flex-wrap gap-3">
      {!connected ? <button className={button} disabled={busy || !state?.can_join} onClick={() => void join()}>ورود به جلسه</button> : <>
        <button className={button} aria-pressed={mic} onClick={() => void toggle("mic")}>{mic ? "قطع میکروفون" : "روشن‌کردن میکروفون"}</button>
        <button className={button} aria-pressed={camera} onClick={() => void toggle("camera")}>{camera ? "قطع دوربین" : "روشن‌کردن دوربین"}</button>
        <button className={button} onClick={() => { socket.current?.close(); void room.current?.disconnect(); }}>خروج از اتاق</button>
      </>}
      {state?.role === "interviewer" && <button className={button} disabled={busy || !state.can_join} onClick={() => void end()}>پایان جلسه برای همه</button>}
      <a href="/" className={button}>بازگشت به داشبورد</a>
    </div>
  </section>;
}
