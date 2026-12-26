import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import InterviewAnalyticsPanel from "./InterviewAnalyticsPanel";
import { fetchInterviewAnalytics } from "../../services/interviewsApi";
import { clearToken, setToken } from "../../services/tokenStorage";
import { getToken } from "../../services/tokenStorage";
import { refreshAccessToken } from "../../services/apiClient";

jest.mock("../../services/interviewsApi", () => ({ fetchInterviewAnalytics: jest.fn() }));

const original = window.WebSocket;
const fetchReport = jest.mocked(fetchInterviewAnalytics);
const manager = { id: "manager", role: "HR_Manager", tenant_id: "org" };
const pending = { interview_id: "one", status: "pending" } as const;
const completed = { ...pending, status: "completed", completed_at: "2026-01-02T00:00:00Z",
  summary: { text: "گزارش آمادهٔ بررسی است.", recording_ref: "test" } } as const;
const ready = { version: 1, event_id: "00000000-0000-4000-8000-000000000001", analysis_version: "descriptive-v1",
  event_type: "INTERVIEW_ANALYTICS_READY", interview_id: "one", completed_at: completed.completed_at };
const processing = { ...ready, event_id: "00000000-0000-4000-8000-000000000002",
  event_type: "INTERVIEW_ANALYTICS_STATUS", status: "processing", updated_at: "2026-01-01T00:00:00Z" };
const sockets: Socket[] = [];
class Socket {
  send = jest.fn();
  close = jest.fn();
  onopen?: () => void;
  onmessage?: (event: { data: string }) => void;
  onclose?: (event: { code: number }) => void;
  constructor(public url: URL) { sockets.push(this); }
  emit(event: unknown) { this.onmessage?.({ data: JSON.stringify(event) }); }
  open() { this.onopen?.(); this.emit({ event_type: "INTERVIEW_ANALYTICS_CONNECTED", version: 1 }); }
}

function mount(viewer = manager, ids = ["one"]) {
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>{ids.map((id, i) =>
    <InterviewAnalyticsPanel key={i} viewer={viewer} interviewerId="assigned" interviewId={id} />
  )}</QueryClientProvider>);
  return { ...view, client };
}
async function advance(ms = 20) {
  await act(async () => { await jest.advanceTimersByTimeAsync(ms); });
}

beforeEach(() => {
  jest.useFakeTimers();
  window.WebSocket = Socket as unknown as typeof WebSocket;
  sockets.length = 0;
  setToken("first");
  fetchReport.mockReset().mockResolvedValue(pending);
});
afterEach(() => {
  cleanup();
  clearToken();
  window.WebSocket = original;
  jest.useRealTimers();
});

test("پیام ورود، تغییر وضعیت، حذف تکرار و پیام‌های قدیمی", async () => {
  mount();
  const ws = sockets[0];
  act(() => ws.open());
  await advance();
  expect(ws.url.pathname).toBe("/api/v1/notifications/interview-analytics");
  expect(ws.url.search).toBe("");
  expect(JSON.parse(ws.send.mock.calls[0][0])).toEqual({ access_token: "first", status_updates: true });
  ws.emit({ ...ready, event_id: "bad" });
  ws.emit({ ...ready, version: 2 });
  ws.onmessage?.({ data: "{" });
  ws.emit({ ...ready, interview_id: "two" });
  await advance(300);
  expect(fetchReport).toHaveBeenCalledTimes(1);
  fetchReport.mockResolvedValue({ ...pending, status: "processing" });
  ws.emit(processing);
  await advance(200);
  expect(screen.getByText(/در حال انجام/)).toBeVisible();
  fetchReport.mockResolvedValue(completed);
  for (let i = 0; i < 30; i++) ws.emit(ready);
  await advance(200);
  expect(screen.getByRole("note")).toBeVisible();
  ws.emit(processing);
  ws.emit(ready);
  await advance(65000);
  expect(fetchReport).toHaveBeenCalledTimes(3);
});

test("پس از ثبت رضایت، اعلان معتبر مجوز گزارش را از سرور دوباره بررسی می‌کند", async () => {
  fetchReport.mockRejectedValueOnce({ status: 403 }).mockResolvedValue(completed);
  mount();
  act(() => sockets[0].open());
  await advance(6000);
  expect(fetchReport).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("note")).toBeNull();
  sockets[0].emit(ready);
  await advance(250);
  expect(screen.getByRole("note")).toBeVisible();
  expect(fetchReport).toHaveBeenCalledTimes(2);
});

test("اشتراک اتصال بین چند پنل و لغو درخواست هنگام خروج", async () => {
  fetchReport.mockImplementation(() => new Promise(() => {}));
  const view = mount(manager, ["one", "two", "one"]);
  expect(fetchReport).toHaveBeenCalledTimes(2);
  expect(sockets).toHaveLength(1);
  const signal = fetchReport.mock.calls[0][1]!;
  act(clearToken);
  await advance();
  expect(signal.aborted).toBe(true);
  expect(view.client.getQueryCache().getAll()).toHaveLength(0);
  expect(sockets[0].close).toHaveBeenCalledTimes(1);
  expect(sockets[0].onmessage).toBeNull();
});

test("قطع اتصال، بازیابی اعلان از دست‌رفته و توقف زمان‌سنج‌ها", async () => {
  const view = mount();
  act(() => sockets[0].open());
  await advance();
  act(() => sockets[0].onclose?.({ code: 1006 }));
  await advance(1400);
  expect(sockets).toHaveLength(2);
  fetchReport.mockResolvedValue(completed);
  act(() => sockets[1].open());
  await advance(300);
  expect(screen.getByRole("note")).toBeVisible();
  act(() => sockets[1].onclose?.({ code: 1006 }));
  view.unmount();
  await advance(65000);
  expect(sockets).toHaveLength(2);
});

test("مصاحبه‌کنندهٔ منصوب فقط از درخواست دوره‌ای استفاده می‌کند", async () => {
  mount({ ...manager, role: "Interviewer", id: "assigned" });
  await advance();
  fetchReport.mockResolvedValue({ ...pending, status: "failed" });
  await advance(5200);
  expect(screen.getByRole("alert")).toHaveTextContent("ناموفق");
  await advance(60000);
  expect(fetchReport).toHaveBeenCalledTimes(2);
  expect(sockets).toHaveLength(0);
  fetchReport.mockResolvedValue(completed);
  fireEvent.click(screen.getByText("بررسی دوباره"));
  await advance();
  expect(screen.getByRole("note")).toBeVisible();
});

test("انقضای نشست موجب بررسی مجدد و تعویض توکن موجب اتصال جدید می‌شود", async () => {
  mount();
  await advance();
  sockets[0].onclose?.({ code: 1008 });
  await advance(250);
  expect(fetchReport).toHaveBeenCalledTimes(2);
  act(() => setToken("second"));
  act(() => sockets[1].open());
  expect(JSON.parse(sockets[1].send.mock.calls[0][0]).access_token).toBe("second");
  act(() => setToken("x." + btoa(JSON.stringify({ tid: "elsewhere", sub: "manager" })) + ".x"));
  expect(screen.getByRole("alert")).toHaveTextContent("نشست کاربری تغییر");
  await advance(30000);
  expect(sockets).toHaveLength(2);
});

test("تعداد تلاش‌های اتصال محدود است و مسیر جایگزین فعال می‌ماند", async () => {
  mount();
  for (let i = 0; i < 7; i++) {
    sockets[i].onclose?.({ code: 1006 });
    await advance(31000);
  }
  expect(sockets).toHaveLength(7);
  expect(fetchReport.mock.calls.length).toBeGreaterThan(7);
  expect(fetchReport.mock.calls.length).toBeLessThan(46);
});

test("پاسخ دیرهنگام نوسازی پس از خروج، نشست قبلی را باز نمی‌گرداند", async () => {
  const originalFetch = global.fetch;
  try {
    global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ access_token: "expired" }) });
    const refreshing = refreshAccessToken();
    clearToken();
    expect(await refreshing).toBe(false);
    expect(getToken()).toBeNull();
  } finally { global.fetch = originalFetch; }
});

test("اعلان هم‌زمان با درخواست اولیه پس از پایان درخواست اعمال می‌شود", async () => {
  let finish!: (value: typeof pending) => void;
  fetchReport.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; })).mockResolvedValue(completed);
  mount();
  act(() => sockets[0].open());
  sockets[0].emit(ready);
  await advance(200);
  expect(fetchReport).toHaveBeenCalledTimes(1);
  finish(pending);
  await advance(600);
  expect(screen.getByRole("note")).toBeVisible();
  expect(fetchReport).toHaveBeenCalledTimes(2);
});

test("خطای موقت گزارش را حفظ می‌کند و لغو مجوز آن را پنهان می‌کند", async () => {
  fetchReport.mockResolvedValue(completed);
  const { client } = mount();
  await advance();
  const report = screen.getByRole("note");
  fetchReport.mockRejectedValue({ status: 503 });
  void client.invalidateQueries();
  await advance(1500);
  expect(screen.getByRole("note")).toBe(report);
  expect(screen.getByText(/آخرین گزارش/)).toBeVisible();
  fetchReport.mockRejectedValue({ status: 403 });
  fireEvent.click(screen.getByText("بررسی دوباره"));
  await advance();
  expect(screen.queryByRole("note")).toBeNull();
});
