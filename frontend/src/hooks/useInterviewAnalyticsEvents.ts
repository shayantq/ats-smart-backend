import { useEffect, useState } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { getToken } from "../services/tokenStorage";
import type { InterviewAnalyticsReport } from "../types/interview";

type Scope = readonly [string, string, string, string, string];
type Listener = (connected: boolean) => void;
const pools = new WeakMap<QueryClient, Map<string, ReturnType<typeof connection>>>();
const uuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;

function connection(client: QueryClient, prefix: string[], token: string) {
  const members = new Map<string, Set<Listener>>();
  const pending = new Map<string, number>();
  const last = new Map<string, { stamp: number; id: string }>();
  let socket: WebSocket | undefined;
  let retry: number | undefined;
  let timeout: number | undefined;
  let stable: number | undefined;
  let attempts = 0;
  let online = false;
  let stopped = false;
  const active = () => !stopped && token === getToken();

  function state(value: boolean) {
    online = value;
    members.forEach(group => group.forEach(update => update(value)));
  }

  function refresh(id: string, authorizedNotice = false) {
    if (pending.has(id)) return;
    const run = () => {
      pending.delete(id);
      if (!active() || !members.has(id)) return;
      const queryKey = [...prefix, id];
      const query = client.getQueryState(queryKey);
      const code = (query?.error as { status?: number } | null)?.status;
      // ممکن است رضایت پس از باز شدن پنل ثبت شود. اعلان مجاز فقط باعث بررسی دوبارهٔ REST می‌شود.
      if (!query || query.fetchStatus === "paused" || code === 401 || code === 404 ||
          (code === 403 && !authorizedNotice)) return;
      if (query.fetchStatus === "fetching") {
        pending.set(id, window.setTimeout(run, 500));
        return;
      }
      void client.invalidateQueries({ queryKey, exact: true }, { cancelRefetch: false });
    };
    pending.set(id, window.setTimeout(run, 150));
  }

  function message(raw: string) {
    let event;
    try { event = JSON.parse(raw); } catch { return; }
    if (!active() || event?.version !== 1) return;
    if (event.event_type === "INTERVIEW_ANALYTICS_CONNECTED") {
      if (online) return;
      window.clearTimeout(timeout);
      if (attempts) members.forEach((_, id) => refresh(id));
      stable = window.setTimeout(() => { attempts = 0; }, 30000);
      state(true);
      return;
    }
    const id = event.interview_id;
    const ready = event.event_type === "INTERVIEW_ANALYTICS_READY";
    if (!online || !members.has(id) || event.analysis_version !== "descriptive-v1" ||
        typeof event.event_id !== "string" || !uuid.test(event.event_id) ||
        (!ready && (event.event_type !== "INTERVIEW_ANALYTICS_STATUS" ||
          !["processing", "failed"].includes(event.status)))) return;
    const date = ready ? event.completed_at : event.updated_at;
    if (typeof date !== "string" || !Number.isFinite(Date.parse(date))) return;
    const stamp = Date.parse(date);
    const previous = last.get(id);
    if (previous && (previous.id === event.event_id || previous.stamp > stamp)) return;
    last.set(id, { stamp, id: event.event_id });
    const data = client.getQueryData<InterviewAnalyticsReport>([...prefix, id]);
    if (data?.completed_at && Date.parse(data.completed_at) >= stamp) return;
    if (!ready && data?.status === event.status) return;
    refresh(id, true);
  }

  function reconnect() {
    window.clearTimeout(timeout);
    window.clearTimeout(stable);
    state(false);
    if (!active() || attempts >= 6) return;
    retry = window.setTimeout(connect, Math.min(30000, 1000 * 2 ** attempts++) + Math.random() * 300);
  }

  function connect() {
    if (!active()) return;
    try {
      const base = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
      const url = new URL(base.replace(/\/$/, "") + "/notifications/interview-analytics", location.origin);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      url.search = "";
      const current = new WebSocket(url);
      socket = current;
      timeout = window.setTimeout(() => current.close(), 12000);
      current.onopen = () => {
        if (active()) current.send(JSON.stringify({ access_token: token, status_updates: true }));
      };
      current.onmessage = e => message(e.data);
      current.onerror = () => current.close();
      current.onclose = e => {
        current.onmessage = current.onopen = current.onerror = current.onclose = null;
        if (e.code === 1008 && attempts === 0) members.forEach((_, id) => refresh(id));
        reconnect();
      };
    } catch { reconnect(); }
  }

  return {
    add(id: string, update: Listener) {
      const first = members.size === 0;
      if (!members.has(id)) members.set(id, new Set());
      members.get(id)!.add(update);
      update(online);
      if (first) connect();
    },
    remove(id: string, update: Listener) {
      const group = members.get(id);
      group?.delete(update);
      if (!group?.size) {
        members.delete(id);
        window.clearTimeout(pending.get(id));
        pending.delete(id);
        last.delete(id);
      }
      if (members.size) return false;
      stopped = true;
      window.clearTimeout(stable);
      window.clearTimeout(timeout);
      window.clearTimeout(retry);
      if (socket) {
        socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
        socket.close();
      }
      return true;
    },
  };
}

export function useInterviewAnalyticsEvents(key: Scope, token: string | null) {
  const client = useQueryClient();
  const [connected, setConnected] = useState(false);
  const [name, tenant, user, role, interview] = key;
  useEffect(() => {
    if (!token || !["Admin", "HR_Manager"].includes(role)) {
      setConnected(false);
      return;
    }
    const prefix = [name, tenant, user, role];
    const scope = JSON.stringify(prefix);
    const pool = pools.get(client) ?? new Map<string, ReturnType<typeof connection>>();
    pools.set(client, pool);
    const shared = pool.get(scope) ?? connection(client, prefix, token);
    pool.set(scope, shared);
    shared.add(interview, setConnected);
    return () => {
      if (shared.remove(interview, setConnected)) pool.delete(scope);
    };
  }, [client, name, tenant, user, role, interview, token]);
  return connected;
}
