import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import InterviewRoomPage from "./InterviewRoomPage";
import { apiRequest } from "../services/apiClient";
import { Room } from "livekit-client";

jest.mock("../services/apiClient", () => ({ apiRequest: jest.fn() }));
jest.mock("livekit-client", () => ({ Room: jest.fn(), RoomEvent: { TrackSubscribed: "track", AudioPlaybackStatusChanged: "audio" }, Track: { Source: { Camera: "camera", Microphone: "microphone" } } }));

const state = { role: "candidate", can_join: true, consent_version: "interview-recording-ai-v1", consent_status: "pending", recording_status: "idle" };
beforeEach(() => jest.clearAllMocks());

test.each(["success", "failed", "late"])("درخواست مستقیم مجوز گوشی و ارسال مستقل رسانه %s", async mode => {
  const ws = jest.spyOn(window, "WebSocket").mockImplementation(() => ({ close: jest.fn() } as unknown as WebSocket));
  const original = Object.getOwnPropertyDescriptors(navigator);
  Object.defineProperty(navigator, "maxTouchPoints", { configurable: true, value: 5 });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: jest.fn() } });
  const audio = { source: "microphone", stop: jest.fn() };
  const video = { source: "camera", stop: jest.fn(), attach: jest.fn() };
  const publishTrack = jest.fn();
  const createTracks = jest.fn().mockResolvedValueOnce([audio]).mockResolvedValueOnce([video]);
  const connection = {
    on: jest.fn(), connect: jest.fn(), disconnect: jest.fn(),
    localParticipant: { createTracks, publishTrack, getTrackPublication: jest.fn() },
  };
  jest.mocked(Room).mockImplementationOnce(() => connection as unknown as Room);
  jest.mocked(apiRequest).mockResolvedValueOnce(state).mockResolvedValueOnce({ state, token: "test", server_url: "wss://example.test" });
  try {
    render(<InterviewRoomPage interviewId="synthetic" />);
    fireEvent.click(await screen.findByText("ورود به جلسه"));
    const mic = await screen.findByText("روشن‌کردن میکروفون");
    expect(createTracks).not.toHaveBeenCalled();
    if (mode === "late") {
      jest.useFakeTimers();
      let finish!: () => void;
      createTracks.mockReset().mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve([audio]); }));
      fireEvent.click(mic);
      act(() => jest.advanceTimersByTime(30000));
      expect(screen.getByText(/پاسخ نداد/)).toBeInTheDocument();
      await act(async () => finish());
      expect(audio.stop).toHaveBeenCalled();
      expect(publishTrack).not.toHaveBeenCalled();
      return;
    }
    if (mode === "failed") publishTrack.mockRejectedValueOnce(new Error());
    fireEvent.click(mic);
    expect(createTracks).toHaveBeenCalledWith({ audio: true, video: false });
    if (mode === "failed") {
      await screen.findByText(/ارسال به سرور ناموفق/);
      expect(audio.stop).toHaveBeenCalled();
    } else await screen.findByText("قطع میکروفون");
    connection.localParticipant.getTrackPublication.mockReturnValueOnce(undefined).mockReturnValueOnce({ track: video });
    fireEvent.click(screen.getByText("روشن‌کردن دوربین"));
    await screen.findByText("قطع دوربین");
    expect(video.attach).toHaveBeenCalled();
    expect(publishTrack).toHaveBeenCalledWith(video, { source: "camera" });
    expect(connection.disconnect).not.toHaveBeenCalled();
  } finally {
    jest.useRealTimers();
    ws.mockRestore();
    for (const key of ["maxTouchPoints", "mediaDevices"] as const) {
      if (original[key]) Object.defineProperty(navigator, key, original[key]!);
      else Reflect.deleteProperty(navigator, key);
    }
  }
});

test.each([
  ["mic", "granted", "P1"], ["camera", "granted", "P2"], ["mic", "denied", "P3"],
  ["camera", "prompt", "P4"], ["mic", "unknown", "P5"],
])("با خطای %s و وضعیت %s تماس و تصویر دریافتی حفظ می‌شود", async (kind, stateName, code) => {
  const permissions = Object.getOwnPropertyDescriptor(navigator, "permissions");
  const policy = Object.getOwnPropertyDescriptor(document, "featurePolicy");
  Object.defineProperty(document, "featurePolicy", { configurable: true, value: { allowsFeature: () => code !== "P1" } });
  Object.defineProperty(navigator, "permissions", { configurable: true, value: {
    query: jest.fn().mockResolvedValue({ state: stateName }),
  } });
  const ws = jest.spyOn(window, "WebSocket").mockImplementation(() => ({ close: jest.fn() } as unknown as WebSocket));
  const listeners: Record<string, (track?: unknown) => void> = {};
  const mic = jest.fn(), camera = jest.fn(), attach = jest.fn();
  const device = kind === "mic" ? mic : camera;
  device.mockRejectedValueOnce({ name: "NotAllowedError" });
  const connection = {
    on: (key: string, handler: () => void) => { listeners[key] = handler; },
    connect: jest.fn(), disconnect: jest.fn(), startAudio: jest.fn(), startVideo: jest.fn(),
    canPlaybackAudio: false, canPlaybackVideo: true,
    localParticipant: { setMicrophoneEnabled: mic, setCameraEnabled: camera, getTrackPublication: () => ({ track: { attach } }) },
  };
  jest.mocked(Room).mockImplementationOnce(() => connection as unknown as Room);
  jest.mocked(apiRequest).mockResolvedValueOnce(state).mockResolvedValueOnce({ state, token: "test", server_url: "wss://example.test" });
  try {
    render(<InterviewRoomPage interviewId="synthetic" />);
    fireEvent.click(await screen.findByRole("button", { name: "ورود به جلسه" }));
    await screen.findByText(new RegExp(`دسترسی به .*${code}`));
    const remote = document.createElement("video");
    act(() => {
      listeners.track({ attach: () => remote });
      listeners.audio();
    });
    expect(remote).toBeInTheDocument();
    expect(remote.playsInline).toBe(true);
    fireEvent.click(screen.getByText("پخش صدا و تصویر طرف مقابل"));
    expect(connection.startAudio).toHaveBeenCalled();
    fireEvent.click(screen.getByText(kind === "mic" ? "روشن‌کردن میکروفون" : "روشن‌کردن دوربین"));
    await screen.findByText(kind === "mic" ? "قطع میکروفون" : "قطع دوربین");
    expect(device).toHaveBeenCalledTimes(2);
    expect(attach).toHaveBeenCalledTimes(1);
    expect(connection.disconnect).not.toHaveBeenCalled();
    expect(remote).toBeInTheDocument();
  } finally {
    ws.mockRestore();
    if (permissions) Object.defineProperty(navigator, "permissions", permissions);
    else Reflect.deleteProperty(navigator, "permissions");
    if (policy) Object.defineProperty(document, "featurePolicy", policy);
    else Reflect.deleteProperty(document, "featurePolicy");
  }
});

test("بازکردن صفحه دوربین و تماس را خودکار شروع نمی‌کند", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  render(<InterviewRoomPage interviewId="synthetic" />);
  expect(await screen.findByRole("button", { name: "ورود به جلسه" })).toBeEnabled();
  expect(Room).not.toHaveBeenCalled();
  expect(apiRequest).toHaveBeenCalledTimes(1);
});

test("رضایت ضبط تنها با انتخاب هر دو گزینه ارسال می‌شود", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  render(<InterviewRoomPage interviewId="synthetic" />);
  const submit = await screen.findByRole("button", { name: "ثبت رضایت" });
  expect(submit).toBeDisabled();
  const choices = screen.getAllByRole("checkbox");
  fireEvent.click(choices[0]);
  expect(submit).toBeDisabled();
  fireEvent.click(choices[1]);
  fireEvent.click(submit);
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/interview-rooms/synthetic/consent", {
    method: "POST", body: JSON.stringify({ recording: true, ai_analysis: true, version: state.consent_version }),
  }));
});
