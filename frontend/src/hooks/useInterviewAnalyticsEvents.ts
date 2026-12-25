import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getToken } from "../services/tokenStorage";

export function useInterviewAnalyticsEvents(interviewId: string, enabled = true) {
  const client = useQueryClient();
  const seen = useRef(new Set<string>());
  useEffect(() => {
    if (!enabled || !getToken()) return;
    const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
    const url = new URL(`${base}/notifications/interview-analytics`, window.location.origin);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    url.searchParams.set("access_token", getToken() ?? "");
    let socket: WebSocket | undefined;
    let stopped = false;
    let delay = 1000;
    const connect = () => {
      if (stopped) return;
      socket = new WebSocket(url);
      socket.onopen = () => { delay = 1000; };
      socket.onmessage = message => {
        try {
          const event = JSON.parse(message.data) as { event_id?: string; event_type?: string; interview_id?: string };
          if (event.event_type !== "INTERVIEW_ANALYTICS_READY" || event.interview_id !== interviewId) return;
          const id = event.event_id ?? `${event.event_type}:${event.interview_id}`;
          if (seen.current.has(id)) return;
          seen.current.add(id);
          void client.invalidateQueries({ queryKey: ["interview-analytics", interviewId] });
        } catch { /* پیام نامعتبر نادیده گرفته می‌شود */ }
      };
      socket.onclose = () => { if (!stopped) { const wait = delay; delay = Math.min(delay * 2, 30000); window.setTimeout(connect, wait); } };
    };
    connect();
    return () => { stopped = true; socket?.close(); client.removeQueries({ queryKey: ["interview-analytics", interviewId], type: "inactive" }); };
  }, [client, enabled, interviewId]);
}
