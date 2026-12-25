import { fireEvent, render, screen } from "@testing-library/react";
import InterviewTimeline from "./InterviewTimeline";

jest.mock("recharts", () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  LineChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Line: () => <div data-testid="line" />,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
}));

test("shows truthful unavailable state when playback mapping is unverified", () => {
  render(<InterviewTimeline playbackVerified={false} timeline={[{ start_ms: 0, audio: 40 }]} />);
  expect(screen.getByRole("note")).toHaveTextContent("تأیید نشده");
  expect(screen.getAllByTestId("line")).toHaveLength(2);
});

test("shows empty state without timeline measurements", () => {
  render(<InterviewTimeline timeline={[]} />);
  expect(screen.getByRole("status")).toHaveTextContent("داده‌ای ندارد");
});

test("allows independent audio and video series filtering", () => {
  render(<InterviewTimeline timeline={[{ start_ms: 0, audio: 40, video: 60 }]} playbackVerified />);
  expect(screen.getAllByTestId("line")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "صوت" }));
  expect(screen.getAllByTestId("line")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "ویدیو" }));
  expect(screen.queryAllByTestId("line")).toHaveLength(0);
});
