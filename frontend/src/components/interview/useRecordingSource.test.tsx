import { render, screen } from "@testing-library/react";
import InterviewVideoPlayer from "./InterviewVideoPlayer";
import { mediaRange } from "./useRecordingSource";

const size = 64 * 1024 * 1024;
test("درخواست‌های معمول و انتهای فایل فقط یک بلوک می‌خوانند", () => {
  expect(mediaRange(null, size)).toEqual({ start: 0, end: 524288 });
  expect(mediaRange("bytes=32000-", size)).toEqual({ start: 32000, end: 524288 });
  expect(mediaRange("bytes=524288-524300", size)).toEqual({ start: 524288, end: 524301 });
  expect(mediaRange("bytes=-1024", size)).toEqual({ start: size - 1024, end: size });
});

test.each(["bytes=1-0", "bytes=-", "bytes=0-1,4-7", "bytes=67108864-", "items=0-1"])(
  "رد محدودهٔ نامعتبر %s", value => expect(mediaRange(value, size)).toBeNull());

test("بدون پشتیبانی از دریافت تدریجی فایل بزرگ به حافظه منتقل نمی‌شود", async () => {
  const original = global.fetch;
  global.fetch = jest.fn();
  try {
    render(<InterviewVideoPlayer interviewId="test" playbackVerified
      part={{ size, identity: "a".repeat(64), index: 1, duration_ms: 90000, ranges: [], anchors: [] }} />);
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(global.fetch).not.toHaveBeenCalled();
    expect(document.querySelector("video")).toBeNull();
  } finally { global.fetch = original; }
});
