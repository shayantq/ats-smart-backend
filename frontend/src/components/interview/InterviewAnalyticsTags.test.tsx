import { useState, type ComponentProps } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { AnalyticsTag } from "../../types/interview";
import InterviewAnalyticsTags from "./InterviewAnalyticsTags";

type Props = ComponentProps<typeof InterviewAnalyticsTags>;
const pause: AnalyticsTag = {
  code: "EXTENDED_SPEECH_PAUSE", category: "timing", modality: "audio", label: "Speech pause",
  recording_ref: "rec", rule_version: "1", evidence_ids: [0, 1], start_ms: 1234, end_ms: 3456,
};
const level = { ...pause, code: "AUDIO_LEVEL_VARIATION", category: "acoustic", delta_db: 0, change_at_ms: 0, start_ms: 0 };
const face: AnalyticsTag = { ...pause, code: "FACE_VISIBILITY_INTERRUPTION", modality: "video", category: "visibility" };
const joint: AnalyticsTag = { ...pause, code: "CONCURRENT_LOW_AUDIO_AND_VISUAL_QUALITY", modality: "multimodal", category: "quality" };
const report: Props["report"] = {
  interview_id: "one", status: "completed", synchronization: "synchronized", playback_verified: false, tags: [pause],
};
function View(props: Pick<Props, "report" | "playback">) {
  const [selection, set] = useState<AnalyticsTag | null>(null);
  return <InterviewAnalyticsTags {...props} selection={selection} onSelect={set} />;
}
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const open = () => fireEvent.click(button(/مشاهدهٔ شواهد/));
const details = () => within(screen.getByRole("region", { name: "شواهد رخداد" }));
const seek = /رفتن به زمان رخداد/;

test("شش کد، شمارش و ترتیب پایدار بر اساس زمان شروع", () => {
  render(<View report={{ ...report, tags: [pause, face, joint, level,
    { ...pause, code: "LOW_AUDIO_QUALITY", category: "quality" },
    { ...face, code: "INSUFFICIENT_VISUAL_DATA", category: "quality" }] }} />);
  expect(screen.getByRole("heading")).toHaveTextContent("۶");
  expect(screen.getAllByRole("button", { name: /مشاهدهٔ شواهد/ }).map(b => b.querySelector("strong")?.textContent))
    .toEqual(["تغییر سطح صدا", "مکث گفتار", "چهره تشخیص داده نشد", "افت هم‌زمان کیفیت صدا و تصویر",
      "کیفیت پایین صدا", "دادهٔ تصویری ناکافی"]);
  for (const [label, count] of [["صوتی", 3], ["تصویری", 2], ["صوت و تصویر", 1], ["همه", 6]] as const) {
    fireEvent.click(button(label));
    expect(button(label)).toHaveAttribute("aria-pressed", "true");
    expect(button(label)).toHaveAccessibleDescription(count.toLocaleString("fa-IR"));
    expect(screen.getAllByRole("button", { name: /مشاهدهٔ شواهد/ })).toHaveLength(count);
  }
});

test("حذف انتخاب هنگام تغییر فیلتر یا حذف رخداد در گزارش تازه", () => {
  const view = render(<View report={report} />);
  open();
  expect(button(/بستن شواهد/)).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(button("تصویری"));
  expect(screen.getByText(/در این دسته/)).toBeVisible();
  fireEvent.click(button("همه"));
  expect(button(/مشاهدهٔ شواهد/)).toHaveAttribute("aria-expanded", "false");
  open();
  view.rerender(<View report={{ ...report, tags: [face] }} />);
  expect(screen.queryByText(pause.code)).toBeNull();
  expect(button(/چهره/)).toHaveAttribute("aria-expanded", "false");
});

test("فهرست خالی، ناموجود و رخداد مشترک بدون همگام‌سازی", () => {
  const view = render(<View report={{ ...report, tags: [] }} />);
  expect(screen.getByText(/رخداد قابل نمایشی/)).toBeVisible();
  view.rerender(<View report={{ ...report, tags: undefined }} />);
  expect(screen.getByText(/در دسترس نیستند/)).toBeVisible();
  view.rerender(<View report={{ ...report, tags: [joint], synchronization: "unavailable" }} />);
  expect(screen.queryByText(/افت هم‌زمان/)).toBeNull();
});

test("رخداد ناشناخته فقط در همه می‌ماند و اطلاعات ناقص را جعل نمی‌کند", () => {
  render(<View report={{ ...report, tags: [{ code: "NEW", modality: "other" } as unknown as AnalyticsTag] }} />);
  expect(button(/رخداد ناشناخته/)).toHaveTextContent(/نوع نامشخص.*زمان ناموجود/);
  open();
  expect(details().getByText("NEW")).toBeVisible();
  expect(details().getByText(/ارجاعی/)).toBeVisible();
  fireEvent.click(button("صوتی"));
  expect(screen.queryByText("رخداد ناشناخته")).toBeNull();
});

test("زمان صفر، طول بازه، تغییر صفر و ضبط بیش از یک ساعت", () => {
  render(<View report={{ ...report, tags: [level, { ...pause, start_ms: 3661001, end_ms: 3663223 }] }} />);
  expect(button(/تغییر سطح صدا/)).toHaveTextContent(/۰۰:۰۰.*۰۰:۰۳٫۴۵۶.*۰ دسی‌بل/);
  expect(button(/مکث/)).toHaveTextContent(/۰۱:۰۱:۰۱٫۰۰۱.*۰۱:۰۱:۰۳٫۲۲۳.*مدت ۰۰:۰۲٫۲۲۲/);
});

test.each([[-1, 200], [NaN, 200], [300, 200], [300, 300], [300, Infinity]])(
  "بازهٔ نامعتبر %s تا %s مدت و درخواست پخش ندارد", (start_ms, end_ms) => {
    const mapToPlaybackMs = jest.fn();
    render(<View report={{ ...report, playback_verified: true, tags: [{ ...pause, start_ms, end_ms }] }}
      playback={{ sourceAuthorized: () => true, mapToPlaybackMs, onSeek: jest.fn() }} />);
    expect(button(/مکث/)).not.toHaveTextContent(/مدت|NaN|Infinity/);
    open();
    expect(mapToPlaybackMs).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: seek })).toBeNull();
  });

test("شواهد همین گزارش با شناسه و مقدار صفر، واحد، ارجاع گمشده و دادهٔ ناقص", () => {
  const base = { source: { track_index: 8 }, start_ms: 0, end_ms: 3456 };
  render(<View report={{ ...report, tags: [{ ...pause, evidence_ids: [0, 1, 3, 5] }], evidence: [
    { ...base, id: 1, kind: "audio", snr_db: 0, rms_dbfs: -22.5 },
    { ...base, id: 0, kind: "pause", supported: false },
    { ...base, id: 3, kind: "audio" }, { ...base, id: 4, kind: "audio", snr_db: 99 },
  ] }} />);
  open();
  const region = screen.getByRole("region", { name: "شواهد رخداد" });
  expect(region).toHaveTextContent(/شاهد ۰.*پوشش پیوستهٔ صوت · ناکافی.*۰ دسی‌بل.*۲۲٫۵ dBFS/);
  expect(region).toHaveTextContent(/نسبت سیگنال به نویز · ناموجود.*شاهد ۵ · در دسترس نیست/);
  expect(region).not.toHaveTextContent(/۹۹|track_index/);
});

test("شاهد تصویری و محدودیت کیفیت بدون دسترسی به پخش", () => {
  const onSeek = jest.fn();
  render(<View report={{ ...report, tags: [face], evidence: [{ id: 0, source: {}, kind: "video",
    start_ms: 0, end_ms: 3456, face_status: "no_face", issues: ["blur"], confidence: 0 }] }}
    playback={{ sourceAuthorized: () => true, mapToPlaybackMs: () => 99, onSeek }} />);
  open();
  expect(details().getByText(/۰ از ۱۰۰/)).toBeVisible();
  expect(details().getByText(/تاری تصویر/)).toBeVisible();
  expect(screen.getByText(/تطبیق زمان/)).toBeVisible();
  expect(screen.queryByRole("button", { name: seek })).toBeNull();
  expect(onSeek).not.toHaveBeenCalled();
});

test("فقط درخواست صریح با نگاشت معتبر و بدون گرد کردن زمان", () => {
  const mapToPlaybackMs = jest.fn(() => 2134.25);
  const onSeek = jest.fn();
  render(<View report={{ ...report, playback_verified: true }}
    playback={{ sourceAuthorized: () => true, mapToPlaybackMs, onSeek }} />);
  open();
  expect(onSeek).not.toHaveBeenCalled();
  fireEvent.click(button(seek));
  expect(mapToPlaybackMs).toHaveBeenCalledWith(1234, "rec");
  expect(onSeek).toHaveBeenCalledWith(2134.25);
  expect(onSeek).toHaveBeenCalledTimes(1);
});

test("نبود منبع، نبود نگاشت و انقضای مجوز در لحظهٔ درخواست", () => {
  const verified = { ...report, playback_verified: true };
  const view = render(<View report={verified} />);
  open();
  expect(screen.queryByRole("button", { name: seek })).toBeNull();
  let allowed = true;
  const playback = { sourceAuthorized: () => allowed, mapToPlaybackMs: () => null, onSeek: jest.fn() };
  view.rerender(<View report={verified} playback={playback} />);
  expect(screen.queryByRole("button", { name: seek })).toBeNull();
  view.rerender(<View report={verified} playback={{ ...playback, mapToPlaybackMs: () => 0 }} />);
  allowed = false;
  fireEvent.click(button(seek));
  expect(playback.onSeek).not.toHaveBeenCalled();
  expect(details().getByRole("status")).toHaveTextContent(/در دسترس نیست/);
});

test("خطای پخش اطلاعات خصوصی را نمایش نمی‌دهد", async () => {
  render(<View report={{ ...report, playback_verified: true }} playback={{ sourceAuthorized: () => true,
    mapToPlaybackMs: () => 0, onSeek: async () => { throw Error("private-source"); } }} />);
  open();
  fireEvent.click(button(seek));
  expect(await details().findByRole("status")).toHaveTextContent(/در دسترس نیست/);
  expect(screen.queryByText(/private-source|موفق/)).toBeNull();
});
