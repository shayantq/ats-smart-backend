import { fireEvent, render, screen } from "@testing-library/react";
import InterviewVideoPlayer from "./InterviewVideoPlayer";

test("does not render a media element before playback is verified", () => {
  render(<InterviewVideoPlayer src="https://example.invalid/recording.webm" playbackVerified={false} />);
  expect(screen.getByRole("status")).toHaveTextContent("تأیید نگاشت رسانه");
  expect(screen.queryByLabelText("کنترل‌های پخش")).not.toBeInTheDocument();
});

test("renders playback controls for an authorized verified source", () => {
  render(<InterviewVideoPlayer src="https://example.invalid/recording.webm" playbackVerified />);
  const video = document.querySelector("video") as HTMLVideoElement;
  Object.defineProperty(video, "duration", { configurable: true, value: 30 });
  fireEvent.loadedMetadata(video);
  expect(screen.getByLabelText("کنترل‌های پخش")).toBeInTheDocument();
  expect(screen.getByLabelText("پیشرفت ویدیو")).toBeEnabled();
  expect(screen.getByRole("button", { name: "پخش" })).toBeInTheDocument();
});
