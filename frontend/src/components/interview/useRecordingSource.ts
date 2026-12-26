import { useEffect, useState } from "react";
import { getToken, sameSession } from "../../services/tokenStorage";
import type { PlaybackPart } from "../../types/interview";

const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
const block = 4 * 1024 * 1024;
const limitPerRead = 512 * 1024;

export function mediaRange(header: string | null, size: number) {
  const match = /^bytes=(\d*)-(\d*)$/.exec(header ?? "bytes=0-");
  if (!match || (!match[1] && !match[2])) return null;
  const start = match[1] ? Number(match[1]) : Math.max(0, size - Number(match[2]));
  const limit = match[1] && match[2] ? Number(match[2]) + 1 : size;
  const end = Math.min(size, limit, (Math.floor(start / limitPerRead) + 1) * limitPerRead);
  return start < end ? { start, end } : null;
}

async function workerReady() {
  const sw = navigator.serviceWorker;
  const script = new URL("/interview-media.js", location.origin).href;
  const current = await sw.getRegistration("/");
  if (current?.active && current.active.scriptURL !== script) throw Error();
  await sw.register(script, { scope: "/" });
  if (sw.controller?.scriptURL !== script) {
    await new Promise<void>((resolve, reject) => {
      const timeout = window.setTimeout(() => { sw.removeEventListener("controllerchange", ready); reject(Error()); }, 8000);
      function ready() {
        window.clearTimeout(timeout);
        if (sw.controller?.scriptURL === script) resolve(); else reject(Error());
      }
      sw.addEventListener("controllerchange", ready, { once: true });
    });
  }
}

export function useRecordingSource(interviewId: string, part?: PlaybackPart) {
  const [src, setSrc] = useState<string>();
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);
  useEffect(() => {
    if (!part) return;
    const controller = new AbortController();
    const token = getToken();
    const path = base + "/interviews/" + encodeURIComponent(interviewId) + "/analytics/playback/" + part.index;
    let url = "";
    let timer: number | undefined;
    function cleanup() {
      controller.abort();
      window.clearTimeout(timer);
      if (url.startsWith("blob:")) URL.revokeObjectURL(url);
      navigator.serviceWorker?.removeEventListener("message", serve);
    }
    function fail() {
      if (controller.signal.aborted) return;
      cleanup();
      setSrc(undefined);
      setError("دریافت ضبط ممکن نیست. دسترسی، اعتبار نشست و وجود فایل را بررسی کنید.");
    }
    async function request(range?: string, signal = controller.signal) {
      const current = getToken();
      if (!sameSession(token, current)) throw Error();
      const response = await fetch(path, {
        method: range ? "GET" : "HEAD", signal, cache: "no-store", redirect: "error",
        headers: { Authorization: "Bearer " + current, "X-Recording-Identity": part!.identity,
          ...(range ? { Range: range } : {}) },
      });
      if (response.status !== (range ? 206 : 204) || !sameSession(token, getToken())) throw Error();
      return response;
    }
    async function check() {
      try {
        await request();
        if (!controller.signal.aborted) timer = window.setTimeout(check, 15000);
      } catch { fail(); }
    }
    async function serve(event: MessageEvent) {
      if (!part || controller.signal.aborted || event.source !== navigator.serviceWorker.controller ||
          !url || event.data?.media !== url || !event.ports[0]) return;
      const port = event.ports[0];
      const range = mediaRange(event.data.range, part.size);
      if (!range) { port.postMessage(null); port.close(); return; }
      const { start, end } = range;
      const local = new AbortController();
      const cancel = () => local.abort();
      controller.signal.addEventListener("abort", cancel, { once: true });
      port.onmessage = cancel;
      try {
        const response = await request("bytes=" + start + "-" + (end - 1), local.signal);
        const type = response.headers.get("Content-Type");
        if (type !== "video/mp4" && type !== "video/webm") throw Error();
        const bytes = await response.arrayBuffer();
        if (bytes.byteLength !== end - start || !sameSession(token, getToken())) throw Error();
        if (!local.signal.aborted) port.postMessage({ start, bytes, type, size: part.size }, [bytes]);
      } catch {
        if (!local.signal.aborted) { port.postMessage(null); fail(); }
      } finally {
        controller.signal.removeEventListener("abort", cancel);
        port.close();
      }
    }
    async function load(file: PlaybackPart) {
      if (navigator.serviceWorker && window.isSecureContext) {
        await request();
        await workerReady();
        if (controller.signal.aborted) return;
        url = location.origin + "/__interview_media__/" + crypto.randomUUID();
        navigator.serviceWorker.addEventListener("message", serve);
        setSrc(url);
        timer = window.setTimeout(check, 15000);
        return;
      }
      if (file.size > block) throw Error();
      const response = await request("bytes=0-" + (file.size - 1));
      const chunk = await response.blob();
      if (chunk.size !== file.size || !["video/webm", "video/mp4"].includes(chunk.type)) throw Error();
      await request();
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(chunk);
      setSrc(url);
      timer = window.setTimeout(check, 15000);
    }
    setSrc(undefined);
    setError("");
    void load(part).catch(fail);
    return cleanup;
  }, [interviewId, part, attempt]);
  return { src, error, retry: () => retry(n => n + 1) };
}
