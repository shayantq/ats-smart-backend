import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { setToken } from "../../services/tokenStorage";
import { fetchInterviewAnalytics } from "../../services/interviewsApi";
import type { InterviewAnalyticsReport, PlaybackPart } from "../../types/interview";
import InterviewAnalyticsPanel from "./InterviewAnalyticsPanel";
import InterviewVideoPlayer from "./InterviewVideoPlayer";
import { destination, mapTime, measurements, stamp, verifiedParts } from "./interviewPlayback";

jest.mock("../../services/interviewsApi", () => ({ fetchInterviewAnalytics: jest.fn() }));

const part: PlaybackPart = { index: 1, identity: "a".repeat(64), duration_ms: 5000, size: 5,
  anchors: [[0, 371], [2500, 2871.25], [5000, 5371]], ranges: [[371, 2371], [2872, 5371]] };
const tag = { code: "EXTENDED_SPEECH_PAUSE", start_ms: 1500, end_ms: 4000, modality: "audio" as const,
  recording_ref: "rec", evidence_ids: [0], rule_version: "1", label: "مکث گفتار", category: "timing" };
const report: InterviewAnalyticsReport = {
  status: "completed", interview_id: "one", summary: { recording_ref: "rec", duration_ms: 5371 },
  analysis_version: "descriptive-v1", synchronization: "synchronized", playback_verified: true, playback_parts: [part],
  tags: [tag], evidence: [
    { id: 0, kind: "audio", start_ms: 0, end_ms: 5371, source: {}, quality: "ok", rms_dbfs: 0 },
    { id: 1, kind: "video", start_ms: 371, end_ms: 5371, source: {}, quality: "available", confidence: 83.1 },
  ],
  timeline: [{ start_ms: 0, end_ms: 5371, segments: [
    { start_ms: 371, end_ms: 2371, audio_id: 0, video_id: 1, pause_ids: [], gaps: [] },
    { start_ms: 2371, end_ms: 2872, audio_id: null, video_id: null, pause_ids: [], gaps: ["video", "audio"] },
    { start_ms: 2872, end_ms: 5371, audio_id: 0, video_id: 1, pause_ids: [], gaps: [] },
  ] }],
};

test("نگاشت رفت و برگشتی با آفست و دقت زیر میلی‌ثانیه", () => {
  const ms = mapTime(part, 1491.36, "analysis")!;
  expect(ms).toBeCloseTo(1120.247975, 5);
  expect(mapTime(part, ms, "playback")).toBeCloseTo(1491.36, 8);
  expect(destination([part], 371)?.time).toBe(0);
  expect(stamp(3600001)).toBe("۰۱:۰۰:۰۰٫۰۰۱");
});

test.each([0, 370, 2371, 2871, 5371, NaN])("زمان نامعتبر یا داخل شکاف %s", ms => {
  expect(destination([part], ms)).toBeNull();
});

test("نگاشت تأییدنشده، هم‌پوشانی، ترتیب معکوس و شناسهٔ ناقص", () => {
  expect(verifiedParts(report)).toEqual([part]);
  expect(verifiedParts({ ...report, playback_verified: false })).toEqual([]);
  expect(verifiedParts({ ...report, playback_parts: [part, part] })).toEqual([]);
  expect(verifiedParts({ ...report, playback_parts: [{ ...part, anchors: [[0, 1], [5000, 0]] }] })).toEqual([]);
  expect(verifiedParts({ ...report, playback_parts: [{ ...part, identity: "" }] })).toEqual([]);
});

test("اندازه‌گیری صفر، دقت کیفیت و شکاف داده", () => {
  const rows = measurements(report.timeline!, report.evidence);
  expect(rows[1]).toEqual({ time: 371, audio: 0, video: 83.1 });
  expect(rows[2]).toEqual({ time: 2371, audio: null, video: null });
  expect(measurements(report.timeline!, [report.evidence![0]])[1].video).toBeNull();
  expect(measurements(report.timeline!, report.evidence!.map(r => ({ ...r, quality: "invalid" })))[1].audio).toBeNull();
});

function metadata(video: HTMLVideoElement, duration = 5) {
  Object.defineProperty(video, "duration", { configurable: true, value: duration });
  fireEvent.loadedMetadata(video);
}

test("درخواست‌های متوالی قبل از بارگیری و تأیید پس از پایان جستجو", () => {
  const change = jest.fn();
  const view = (time: number) => <InterviewVideoPlayer src="blob:test" playbackVerified seek={{ time }} onTimeChange={change} />;
  const { rerender } = render(view(4000));
  const video = document.querySelector("video")!;
  rerender(view(1250.25));
  expect(video.currentTime).toBe(0);
  metadata(video);
  expect(video.currentTime).toBeCloseTo(1.25025);
  fireEvent.timeUpdate(video);
  expect(change).not.toHaveBeenCalled();
  fireEvent.seeked(video);
  expect(change).toHaveBeenCalledWith(1250.25);
  rerender(view(6000));
  expect(screen.getByRole("alert")).toBeVisible();
});

test("کنترل‌های پخش، توقف، سرعت، صدا و خطای رسانه", () => {
  render(<InterviewVideoPlayer src="blob:test" playbackVerified />);
  const video = document.querySelector("video")!;
  metadata(video);
  video.play = jest.fn().mockResolvedValue(undefined);
  video.pause = jest.fn();
  fireEvent.click(screen.getByText("پخش"));
  expect(video.play).toHaveBeenCalled();
  Object.defineProperty(video, "paused", { value: false });
  fireEvent.play(video);
  fireEvent.click(screen.getByText("توقف"));
  expect(video.pause).toHaveBeenCalled();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "1.5" } });
  expect(video.playbackRate).toBe(1.5);
  fireEvent.click(screen.getByText("قطع صدا"));
  expect(video.muted).toBe(true);
  fireEvent.error(video);
  expect(screen.getByRole("alert")).toHaveTextContent("قالب ویدیو");
});

const original = global.fetch;
beforeEach(() => {
  jest.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  localStorage.setItem("ats_smart_access_token", "fixture");
  URL.createObjectURL = jest.fn(() => "blob:local");
  URL.revokeObjectURL = jest.fn();
  global.fetch = jest.fn().mockResolvedValueOnce({ status: 206, blob: async () => new Blob(["12345"], { type: "video/webm" }) })
    .mockResolvedValue({ status: 204 });
});
afterEach(() => { jest.restoreAllMocks(); global.fetch = original; localStorage.clear(); });

async function show(data = report) {
  jest.mocked(fetchInterviewAnalytics).mockResolvedValue(data);
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>
    <InterviewAnalyticsPanel interviewId="one" interviewerId="assigned" viewer={{ id: "hr", tenant_id: "t", role: "HR_Manager" }} />
  </QueryClientProvider>);
  await waitFor(() => expect(document.querySelector("video")).not.toBeNull());
  const video = document.querySelector("video")!;
  metadata(video);
  return { video, client, ...view };
}

test("نوسازی نشست و بازخوانی گزارش یکسان موقعیت و شواهد را نگه می‌دارند", async () => {
  const payload = btoa(JSON.stringify({ sub: "hr", tid: "t", sid: "session" }));
  setToken("a." + payload + ".old");
  const { video, client } = await show();
  fireEvent.click(screen.getByRole("button", { name: /مکث گفتار · ۰۰:۰۱/, pressed: false }));
  fireEvent.seeked(video);
  const position = video.currentTime;
  expect(position).toBeGreaterThan(0);
  act(() => setToken("b." + payload + ".new"));
  jest.mocked(fetchInterviewAnalytics).mockResolvedValue(JSON.parse(JSON.stringify(report)));
  await act(async () => { await client.invalidateQueries(); });
  expect(document.querySelector("video")).toBe(video);
  expect(video.currentTime).toBe(position);
  expect(screen.getByRole("button", { name: /مکث گفتار · ۰۰:۰۱/, pressed: true })).toBeVisible();
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
});

test("انتخاب رخداد، شواهد، خط زمانی و حرکت دستی بدون چرخهٔ جستجو", async () => {
  const { video, unmount } = await show();
  expect(global.fetch).toHaveBeenCalledWith(expect.stringContaining("/playback/1"), expect.objectContaining({
    headers: expect.objectContaining({ Range: "bytes=0-4", "X-Recording-Identity": part.identity }),
  }));
  expect(screen.getByText(/سطح مؤثر صدا \(dBFS/)).toBeVisible();
  expect(screen.getByText(/اطمینان به کیفیت تصویر/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /مشاهدهٔ شواهد/ }));
  expect(screen.getByRole("region", { name: "شواهد رخداد" })).toBeVisible();
  expect(video.currentTime).toBeCloseTo(1.128887, 5);
  fireEvent.seeked(video);
  expect(screen.getByText(/موقعیت تحلیل/)).toHaveTextContent("۰۰:۰۱٫۵۰۰");
  fireEvent.change(screen.getByLabelText(/رفتن به یک اندازه/), { target: { value: "371" } });
  expect(video.currentTime).toBe(0);
  fireEvent.seeked(video);
  fireEvent.click(screen.getByRole("button", { name: /مکث گفتار · ۰۰:۰۱/, pressed: false }));
  expect(video.currentTime).toBeCloseTo(1.128887, 5);
  fireEvent.seeked(video);
  video.currentTime = 3.5;
  fireEvent.timeUpdate(video);
  expect(video.currentTime).toBe(3.5);
  expect(screen.getByText(/موقعیت تحلیل/)).toHaveTextContent("۰۰:۰۳٫۸۷۱");
  video.currentTime = 2.3;
  fireEvent.timeUpdate(video);
  expect(screen.queryByText(/موقعیت تحلیل/)).toBeNull();
  unmount();
  expect(video).not.toHaveAttribute("src");
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:local");
});

test("مرجع ضبط متفاوت امکان جستجو ندارد", async () => {
  const { video } = await show({ ...report, tags: [{ ...tag, recording_ref: "other" }] });
  fireEvent.click(screen.getByRole("button", { name: /مشاهدهٔ شواهد/ }));
  expect(video.currentTime).toBe(0);
  expect(screen.getByText(/در محدودهٔ تأییدشده/)).toBeVisible();
});

test("انقضای دسترسی هنگام دریافت فایل", async () => {
  global.fetch = jest.fn().mockResolvedValue({ status: 401 });
  render(<InterviewVideoPlayer part={part} interviewId="one" playbackVerified />);
  expect(await screen.findByRole("alert")).toHaveTextContent("اعتبار نشست");
  expect(document.querySelector("video")).toBeNull();
});
