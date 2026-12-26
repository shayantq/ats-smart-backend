import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import InterviewAnalyticsPanel from "./InterviewAnalyticsPanel";
import InterviewRow from "./InterviewRow";
import { fetchInterviewAnalytics, fetchInterviewPage, submitInterviewEvaluation } from "../../services/interviewsApi";
import { renderWithProviders, mockFetchRoutes, jsonResponse } from "../../test/renderWithProviders";
import { fetchCurrentUser } from "../../services/authApi";
import { setUser } from "../../store/slices/authSlice";
import TodayInterviewsPanel from "./TodayInterviewsPanel";
import type { Interview, InterviewAnalyticsReport } from "../../types/interview";
import { ToastProvider } from "../../context/ToastContext";

jest.mock("../../services/interviewsApi", () => ({ fetchInterviewAnalytics: jest.fn(), fetchInterviewPage: jest.fn(), submitInterviewEvaluation: jest.fn() }));
jest.mock("./InterviewVideoPlayer", () => () => <div data-testid="video-player" />);
jest.mock("./InterviewTimeline", () => ({ currentTimeMs }: { currentTimeMs: number }) =>
  <div data-testid="timeline" data-time={currentTimeMs} />);

const viewer = { id: "manager", role: "HR_Manager", tenant_id: "org" };
const fetchReport = jest.mocked(fetchInterviewAnalytics);
beforeEach(() => fetchReport.mockReset());

const report = {
  interview_id: "i-1",
  synchronization: "synchronized",
  status: "completed",
  playback_verified: false,
  tags: [
    { code: "audio-1", label: "Audio cue", modality: "audio", start_ms: 1000, end_ms: 2000 },
    { code: "video-1", label: "Video cue", modality: "video", start_ms: 3000, end_ms: 4000 },
    { code: "multi-1", label: "Multimodal cue", modality: "multimodal", start_ms: 5000, end_ms: 6000 },
  ],
} as never;

function renderPanel(user = viewer) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  const panel = (identity: typeof viewer) => <QueryClientProvider client={client}>
    <InterviewAnalyticsPanel interviewId="i-1" interviewerId="assigned" viewer={identity} />
  </QueryClientProvider>;
  const view = render(panel(user));
  return { ...view, changeUser: (identity: typeof viewer) => view.rerender(panel(identity)) };
}

test("فیلتر modality فقط تگ‌های همان modality را نمایش می‌دهد و aria-pressed را به‌روز می‌کند", async () => {
  jest.mocked(fetchInterviewAnalytics).mockResolvedValue(report);
  renderPanel();

  expect(await screen.findByText("Audio cue")).toBeInTheDocument();
  const audio = screen.getByRole("button", { name: "صوتی" });
  const video = screen.getByRole("button", { name: "تصویری" });
  const multimodal = screen.getByRole("button", { name: "صوت و تصویر" });
  expect(screen.getByText("Video cue")).toBeInTheDocument();
  expect(audio).toHaveAttribute("aria-pressed", "false");

  fireEvent.click(video);
  expect(video).toHaveAttribute("aria-pressed", "true");
  expect(audio).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("Video cue")).toBeInTheDocument();
  expect(screen.queryByText("Audio cue")).not.toBeInTheDocument();
  expect(screen.queryByText("Multimodal cue")).not.toBeInTheDocument();

  fireEvent.click(multimodal);
  expect(multimodal).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("Multimodal cue")).toBeInTheDocument();
  expect(screen.queryByText("Video cue")).not.toBeInTheDocument();
});

const complete: InterviewAnalyticsReport = {
  interview_id: "i-1", status: "completed", completed_at: "2026-02-01T10:20:00Z", analysis_version: "descriptive-v1",
  summary: {
    language: "fa", recording_ref: "rec1", duration_ms: 12050, usable_ms: { audio: 12050, video: 12050 },
    text: "مدت ضبط ۱۲٫۰۵ ثانیه. مکث گفتار، ۱ مورد. تغییر سطح صدا، ۱ مورد.",
  },
  synchronization: "synchronized", limitations: [], playback_verified: false,
  quality_confidence: { overall: 78.1234, audio: 100, video: 78.1234, source_video: 92 },
  module_quality: {
    audio_tracks: [{ track_index: 0, recording_wpm: 84.5, wpm_good_quality_windows: 84.5, duration_sec: 12.05, coverage_fraction: 1 }],
    video_modules: { facial_movement: 72, upper_body: 64, head_pose: 83, gaze_proxy: null },
  },
  tags: [
    { code: "EXTENDED_SPEECH_PAUSE", category: "timing", modality: "audio", label: "مکث گفتار",
      start_ms: 2000, end_ms: 4500, rule_version: "1", recording_ref: "rec1", evidence_ids: [1, 2] },
    { code: "AUDIO_LEVEL_VARIATION", category: "acoustic", modality: "audio", label: "تغییر سطح صدا",
      start_ms: 5000, end_ms: 6000, change_at_ms: 5000, delta_db: 6.25, rule_version: "1", recording_ref: "rec1", evidence_ids: [2, 3] },
  ],
  evidence: [
    { id: 1, kind: "pause", source: { track_index: 0 }, supported: true, start_ms: 2000, end_ms: 4500 },
    { id: 2, kind: "audio", quality: "ok", source: { track_index: 0 }, start_ms: 0, end_ms: 5000 },
    { id: 3, kind: "audio", quality: "ok", source: { track_index: 0 }, start_ms: 5000, end_ms: 12050 },
  ],
  timeline: [{ start_ms: 0, end_ms: 5000, segments: [
    { start_ms: 0, end_ms: 5000, audio_id: 2, video_id: null, pause_ids: [1], gaps: [] },
  ] }],
};
const metric = (name: string) => screen.getByRole("article", { name });

test.each([viewer, { ...viewer, role: "Admin" }, { ...viewer, role: "Interviewer", id: "assigned" }])(
  "گزارش مجاز با نقش $role و شاخص‌های واقعی", async user => {
    fetchReport.mockResolvedValue(complete);
    renderPanel(user);
    expect(screen.getByText("i-1")).toBeInTheDocument();
    expect(await screen.findByText(complete.summary!.text!)).toBeVisible();
    expect(fetchReport).toHaveBeenCalledWith("i-1", expect.any(AbortSignal));
    expect(screen.getByText("descriptive-v1")).toBeVisible();
    expect(screen.getByText(/زمان تکمیل/)).toHaveAttribute("datetime", complete.completed_at);
    expect(metric("مدت ضبط")).toHaveTextContent(/۱۲٫۰۵.*ثانیه/);
    expect(metric("نرخ گفتار کل مسیر")).toHaveTextContent(/۸۴٫۵.*واژه در دقیقه/);
    expect(metric("مکث‌های گفتار")).toHaveTextContent(/۱.*مورد/);
    expect(metric("تغییر سطح صدا")).toHaveAccessibleDescription(/دو پنجره/);
    expect(screen.getByText(/دسی‌بل/)).toHaveTextContent("۶٫۲۵");
    expect(screen.getByRole("note")).toHaveTextContent(/نباید تنها بر پایه/);
    for (const [name, value] of [["کیفیت کلی داده", "78.1234"], ["کیفیت صوت", "100"], ["کیفیت تصویر", "78.1234"], ["کیفیت ویدیوی منبع", "92"]]) {
      expect(screen.getByRole("meter", { name })).toHaveAttribute("aria-valuenow", value);
    }
    fireEvent.click(screen.getByRole("button", { name: /مکث گفتار/ }));
    expect(screen.getByTestId("timeline")).toHaveAttribute("data-time", "2000");
    expect(screen.getByTestId("video-player")).toBeInTheDocument();
  }
);

test("صفر، مقدار ناموجود، شواهد ناکافی و همگام‌سازی در ریشهٔ پاسخ", async () => {
  fetchReport.mockResolvedValue({
    ...complete, synchronization: "unavailable", limitations: ["video_incomplete"],
    summary: { ...complete.summary, usable_ms: { audio: 9000, video: 0 }, synchronization: "synchronized" },
    evidence: [{ id: 4, kind: "video", source: {}, quality: "insufficient_visual_data", start_ms: 0, end_ms: 9000 }],
    tags: [], quality_confidence: { audio: 0, overall: null, video: null },
    module_quality: { audio_tracks: [{ track_index: 0, recording_wpm: null, wpm_good_quality_windows: 0, coverage_fraction: 0.4567 }] },
    stress: 99, recommendation: "توصیه ساختگی",
  } as InterviewAnalyticsReport);
  renderPanel();
  await screen.findByText(/دادهٔ تصویری ناکافی/);
  expect(screen.getByText(/همگام‌سازی صدا و تصویر · تأیید نشده/)).toBeVisible();
  expect(screen.getByRole("meter", { name: "کیفیت صوت" })).toHaveAttribute("aria-valuenow", "0");
  expect(screen.queryByRole("meter", { name: "کیفیت کلی داده" })).toBeNull();
  expect(screen.getByText("کیفیت کلی داده").parentElement).toHaveTextContent("در دسترس نیست");
  expect(metric("نرخ گفتار کل مسیر")).toHaveTextContent("در دسترس نیست");
  expect(metric("نرخ گفتار در صوت معتبر")).toHaveTextContent(/۰.*واژه/);
  expect(metric("پوشش تحلیل صوت")).toHaveTextContent(/۴۵٫۶۷.*درصد/);
  expect(metric("تصویر قابل استفاده")).toHaveTextContent(/۰.*ثانیه/);
  expect(metric("وقفه در تشخیص چهره")).toHaveTextContent("در دسترس نیست");
  expect(metric("مکث‌های گفتار")).toHaveTextContent(/۰.*مورد/);
  expect(screen.getByText(/سرعت پاسخ، ثبات لحن/)).toHaveTextContent("در دسترس نیستند");
  expect(screen.queryByText(/توصیه ساختگی/)).toBeNull();
});

test("پاسخ خالی و دادهٔ اختیاری نامعتبر عدد ساختگی تولید نمی‌کند", async () => {
  fetchReport.mockResolvedValue({ interview_id: "i-1", status: "completed", quality_confidence: { overall: 130 },
    summary: { text: {} }, tags: [null], timeline: [null], module_quality: { audio_tracks: "bad" } } as unknown as InterviewAnalyticsReport);
  renderPanel();
  await screen.findByText(/داده‌ای برای نمایش ندارد/);
  expect(metric("مدت ضبط")).toHaveTextContent("در دسترس نیست");
  expect(screen.queryByRole("meter")).toBeNull();
});

test.each([
  ["pending", "تحلیل در صف پردازش است."], ["processing", "تحلیل مصاحبه در حال انجام است."],
  ["failed", "تحلیل مصاحبه ناموفق بود. می‌توانید وضعیت را دوباره بررسی کنید."],
  ["unavailable", "گزارش تحلیل در دسترس نیست."],
] as const)("وضعیت %s پیش از تکمیل شاخص ندارد", async (status, message) => {
  fetchReport.mockResolvedValue({ ...complete, status });
  renderPanel();
  expect(screen.getByText(/در حال دریافت گزارش/)).toBeVisible();
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("article")).toBeNull();
  expect(screen.queryByText(complete.summary!.text!)).toBeNull();
});

test.each([401, 403, 404])("خطای دسترسی %i بدون بازخوانی خودکار", async status => {
  fetchReport.mockRejectedValue({ status });
  renderPanel();
  await screen.findByRole("alert");
  expect(fetchReport).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("بررسی دوباره")).toBeNull();
});

test("پس از خطای شبکه بازخوانی صریح انجام می‌شود", async () => {
  fetchReport.mockRejectedValueOnce(new Error()).mockRejectedValueOnce(new Error()).mockResolvedValue(complete);
  renderPanel();
  await screen.findByText(/اتصال شبکه را بررسی کنید/);
  fireEvent.click(screen.getByRole("button", { name: "بررسی دوباره" }));
  expect(await screen.findByText(complete.summary!.text!)).toBeVisible();
});

test.each([{ ...viewer, role: "Candidate" }, { ...viewer, role: "Interviewer" }, { ...viewer, tenant_id: "" }])(
  "کاربر بدون مجوز $role گزارش نمی‌گیرد", user => {
    renderPanel(user);
    expect(screen.getByRole("alert")).toBeVisible();
    expect(fetchReport).not.toHaveBeenCalled();
  }
);

test.each([{ ...viewer, tenant_id: "other" }, { ...viewer, id: "other" }])("گزارش قبلی پس از تغییر هویت یا سازمان نمایش داده نمی‌شود", async next => {
  fetchReport.mockResolvedValueOnce(complete).mockRejectedValueOnce({ status: 404 });
  const view = renderPanel();
  await screen.findByText(complete.summary!.text!);
  view.changeUser(next);
  expect(screen.queryByText(complete.summary!.text!)).toBeNull();
  await screen.findByRole("alert");
  expect(fetchReport).toHaveBeenCalledTimes(2);
});

test("پاسخ مربوط به مصاحبهٔ دیگر نمایش داده نمی‌شود", async () => {
  fetchReport.mockResolvedValue({ ...complete, interview_id: "different" });
  renderPanel();
  await screen.findByRole("alert");
  expect(screen.queryByText(complete.summary!.text!)).toBeNull();
});

const interview: Interview = {
    interview_id: "i-1", interviewer_id: "assigned", interviewer_name: "مصاحبه‌کننده", application_id: "a",
    candidate_name: "کارجو", job_title: "طراح", status: "Pending", scheduled_at: null, room_id: "room",
    media_status: "recorded", meeting_link: null, evaluation_scores: null, feedback_text: null, overall_score: null, evaluated_at: null,
};

test("مصاحبه‌کننده از فهرست ضبط‌ها فقط گزارش مصاحبهٔ خودش را باز می‌کند", async () => {
  mockFetchRoutes({ "/auth/me": () => jsonResponse({ user_id: "assigned", role: "Interviewer", email: "test@example.test", tenant_id: "org" }) });
  const user = await fetchCurrentUser();
  expect(user.tenant_id).toBe("org");
  jest.mocked(fetchInterviewPage).mockImplementation(async filters => ({
    items: filters.recorded ? [interview, { ...interview, interview_id: "i-2", interviewer_id: "other" }] : [],
    next_cursor: null, previous_cursor: null, has_previous: false, has_next: false,
  }));
  fetchReport.mockResolvedValue(complete);
  const { store } = renderWithProviders(<TodayInterviewsPanel />);
  act(() => { store.dispatch(setUser(user)); });
  fireEvent.click(screen.getByRole("button", { name: "ضبط‌شده‌ها" }));
  fireEvent.click(await screen.findByRole("tab", { name: "گزارش تحلیلی" }));
  await screen.findByText(complete.summary!.text!);
  expect(fetchReport).toHaveBeenCalledTimes(1);
  act(() => { store.dispatch(setUser({ ...user, role: "Candidate" })); });
  expect(screen.queryByText(complete.summary!.text!)).toBeNull();
  expect(screen.queryByRole("tab", { name: "گزارش تحلیلی" })).toBeNull();
});

test("جابجایی صفحه‌کلید بین زبانه‌ها بازخورد ارزیابی را حفظ می‌کند", async () => {
  fetchReport.mockResolvedValue(complete);
  jest.mocked(submitInterviewEvaluation).mockResolvedValue(interview);
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><ToastProvider>
    <InterviewRow interview={interview} viewer={viewer} />
  </ToastProvider></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: /ثبت ارزیابی/ }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "یادداشت مصاحبه" } });
  expect(fetchReport).not.toHaveBeenCalled();
  const evaluation = screen.getByRole("tab", { name: "ارزیابی مصاحبه" });
  const analytics = screen.getByRole("tab", { name: "گزارش تحلیلی" });
  fireEvent.keyDown(evaluation, { key: "ArrowLeft" });
  expect(analytics).toHaveFocus();
  expect(analytics).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tabpanel")).toHaveAccessibleName("گزارش تحلیلی");
  await screen.findByText(complete.summary!.text!);
  fireEvent.keyDown(analytics, { key: "Home" });
  expect(evaluation).toHaveFocus();
  expect(screen.getByRole("textbox")).toHaveValue("یادداشت مصاحبه");
  fireEvent.click(screen.getByRole("button", { name: "ثبت ارزیابی" }));
  await waitFor(() => expect(submitInterviewEvaluation).toHaveBeenCalledWith("i-1", expect.objectContaining({ feedback_text: "یادداشت مصاحبه" })));
});
