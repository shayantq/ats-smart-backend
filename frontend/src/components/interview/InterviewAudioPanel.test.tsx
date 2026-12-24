import { fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fetchInterviewAudioAnalysis, fetchInterviewPage } from "../../services/interviewsApi";
import type { AudioAnalysis, Interview } from "../../types/interview";
import TodayInterviewsPanel from "./TodayInterviewsPanel";
import InterviewRow from "./InterviewRow";

jest.mock("../../services/interviewsApi", () => ({ fetchInterviewAudioAnalysis: jest.fn(), fetchInterviewPage: jest.fn() }));
jest.mock("../../store/hooks", () => ({ useAppSelector: () => true }));

const interview: Interview = {
  interview_id: "synthetic-interview", application_id: "synthetic-application", interviewer_id: "test-interviewer",
  interviewer_name: "مصاحبه‌کنندهٔ آزمایشی", candidate_name: "کارجوی آزمایشی", job_title: "آگهی آزمایشی", scheduled_at: null,
  meeting_link: null, room_id: "fixture-room", room_link: "/interview-room/fixture", media_status: "recorded",
  status: "Pending", evaluation_scores: null, overall_score: null, feedback_text: null, evaluated_at: null,
};

const ready: AudioAnalysis = {
  status: "ready",
  tracks: [{
    track_index: 0, duration_sec: 10,
    speech: { word_count: 3, recording_wpm: null, wpm_good_quality_windows: 36, coverage_fraction: 0.5, analyzed_duration_sec: 5, long_pauses: [] },
    windows: [
      { start_sec: 0, end_sec: 5, quality: "low_audio_quality", quality_reasons: ["snr_below_threshold"], snr_db: 4, rms_dbfs: -50,
        snr_method: "speech_nonspeech_power_estimate", noise_reference_frames: 10, acoustics: null },
      { start_sec: 5, end_sec: 10, quality: "ok", quality_reasons: [], snr_db: 20, rms_dbfs: -25,
        snr_method: "speech_nonspeech_power_estimate", noise_reference_frames: 30,
        acoustics: { f0_mean_hz: 120, f0_std_hz: 10, voiced_frame_fraction: 0.7, jitter_local_ratio: null,
          shimmer_local_ratio: null, mfcc_mean: Array(13).fill(0), mfcc_variance: Array(13).fill(0) } },
    ],
  }],
  turn_taking: { status: "missing_interviewer_track", intervals: [] },
  turn_taking_latency: null,
};

function display(element: JSX.Element) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
}

beforeEach(() => jest.clearAllMocks());

test("ضبط روزهای قبل در داشبورد پیدا می‌شود و تحلیل فقط با بازکردن همان ردیف خوانده می‌شود", async () => {
  jest.mocked(fetchInterviewPage).mockImplementation(async filters => ({
    items: filters.recorded ? [interview] : [], next_cursor: null, previous_cursor: null, has_next: false, has_previous: false,
  }));
  jest.mocked(fetchInterviewAudioAnalysis).mockResolvedValue(ready);
  display(<TodayInterviewsPanel />);

  fireEvent.click(screen.getByRole("button", { name: "ضبط‌شده‌ها" }));
  const open = await screen.findByRole("button", { name: /مشاهدهٔ تحلیل صوت.*کارجوی آزمایشی/ });
  expect(fetchInterviewPage).toHaveBeenLastCalledWith({ recorded: true }, null, "next", expect.any(Object));
  expect(fetchInterviewAudioAnalysis).not.toHaveBeenCalled();
  expect(screen.queryByRole("link", { name: "ورود به مصاحبه" })).not.toBeInTheDocument();
  fireEvent.click(open);
  expect(await screen.findByText("۱ از ۲ بازه قابل تحلیل")).toBeInTheDocument();
  expect(fetchInterviewAudioAnalysis).toHaveBeenCalledWith(interview.interview_id, expect.any(Object));
  expect(screen.getByText(/ضبط تک‌ترک کارجو/)).toBeInTheDocument();
  const totalRate = screen.getByText("نرخ بیان کل ضبط").parentElement!;
  expect(within(totalRate).getByText("اندازه‌گیری نشده")).toBeInTheDocument();
  fireEvent.click(screen.getByText("بازه‌های صوت و کیفیت ضبط"));
  expect(screen.getByText("نسبت سیگنال به نویز پایین")).toBeInTheDocument();
  expect(screen.getByText("۱۲۰ هرتز")).toBeInTheDocument();
});

test("با بازخوانی و لغو رضایت، اندازه‌گیری قبلی از پنل حذف می‌شود", async () => {
  jest.mocked(fetchInterviewAudioAnalysis).mockResolvedValueOnce(ready).mockResolvedValueOnce({ status: "consent_required" });
  display(<InterviewRow interview={interview} canViewAudio />);
  fireEvent.click(screen.getByRole("button", { name: /مشاهدهٔ تحلیل صوت/ }));
  expect(await screen.findByText("۱ از ۲ بازه قابل تحلیل")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "به‌روزرسانی" }));
  expect(await screen.findByText("نمایش تحلیل به رضایت معتبر کارجو نیاز دارد.")).toBeInTheDocument();
  expect(screen.queryByText("۱ از ۲ بازه قابل تحلیل")).not.toBeInTheDocument();
});

test("ردیف مصاحبه تحلیل صوت را برای نقش فاقد مجوز نمایش نمی‌دهد", () => {
  display(<InterviewRow interview={interview} />);
  expect(screen.queryByRole("button", { name: /تحلیل صوت/ })).not.toBeInTheDocument();
  expect(fetchInterviewAudioAnalysis).not.toHaveBeenCalled();
});
