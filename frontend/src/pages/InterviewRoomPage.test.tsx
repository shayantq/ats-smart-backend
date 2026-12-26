import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import InterviewRoomPage from "./InterviewRoomPage";
import { apiRequest } from "../services/apiClient";
import { Room, Track } from "livekit-client";

jest.mock("../services/apiClient", () => ({ apiRequest: jest.fn() }));
jest.mock("livekit-client", () => {
  const { TextEncoder, TextDecoder } = jest.requireActual("node:util");
  Object.assign(globalThis, { TextEncoder, TextDecoder });
  return {
    Room: jest.fn(),
    RoomEvent: new Proxy({ TrackSubscribed: "track", AudioPlaybackStatusChanged: "audio" }, {
      get: (events, key: string) => Reflect.get(events, key) ?? key,
    }),
    Track: jest.requireActual("livekit-client").Track,
  };
});

function mediaTrack(source: string) {
  const element = document.createElement(source === "microphone" ? "audio" : "video");
  return { source, attach: jest.fn(() => element), detach: jest.fn(), stop: jest.fn() };
}

function participant(identity: string, name = "") {
  const publications = new Map<string, { track: ReturnType<typeof mediaTrack>; isMuted: boolean }>();
  const publishTrack = jest.fn(async (track: ReturnType<typeof mediaTrack>) => {
    const publication = { track, isMuted: false };
    publications.set(track.source, publication);
    return publication;
  });
  const change = (source: string) => jest.fn(async (enabled: boolean) => {
    if (enabled) return publishTrack(mediaTrack(source));
    publications.get(source)?.track.stop();
    publications.delete(source);
  });
  return {
    name, identity, publications, publishTrack, permissions: { canPublish: true, canPublishSources: [1, 2] },
    getTrackPublication: (source: string) => publications.get(source),
    get isMicrophoneEnabled() { return publications.get("microphone")?.isMuted === false; },
    get isCameraEnabled() { return publications.get("camera")?.isMuted === false; },
    get isScreenShareEnabled() { return publications.has("screen_share"); },
    setMicrophoneEnabled: change("microphone"), setCameraEnabled: change("camera"),
    setScreenShareEnabled: change("screen_share"),
  };
}

const state = { role: "candidate", can_join: true, consent_version: "interview-recording-ai-v1", consent_status: "pending", recording_status: "idle" };
beforeEach(() => jest.clearAllMocks());

beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value() { this.setAttribute("open", ""); } });
  Object.defineProperty(HTMLDialogElement.prototype, "close", { configurable: true, value() { this.removeAttribute("open"); } });
});
afterAll(() => {
  delete (HTMLDialogElement.prototype as Partial<HTMLDialogElement>).showModal;
  delete (HTMLDialogElement.prototype as Partial<HTMLDialogElement>).close;
});

test("پیش‌نمایش محلی با صفر فریم ارسالی هشدار دارد و با آغاز ارسال هشدار برطرف می‌شود", async () => {
  const ws = jest.spyOn(window, "WebSocket").mockImplementation(() => ({ close: jest.fn() } as unknown as WebSocket));
  const localParticipant = participant("candidate-test");
  const stats = jest.fn()
    .mockResolvedValueOnce([{ type: "outbound-rtp", framesSent: 0 }])
    .mockResolvedValueOnce([{ type: "outbound-rtp", framesSent: 5 }]);
  const camera = { ...mediaTrack("camera"), getRTCStatsReport: stats };
  localParticipant.setCameraEnabled.mockImplementation(async () => localParticipant.publishTrack(camera));
  jest.mocked(Room).mockImplementationOnce(() => ({
    on: jest.fn(), off: jest.fn(), connect: jest.fn(), disconnect: jest.fn(),
    localParticipant, remoteParticipants: new Map(),
  }) as unknown as Room);
  jest.mocked(apiRequest).mockResolvedValueOnce(state).mockResolvedValueOnce({ state, token: "test", server_url: "wss://example.test" });
  const view = render(<InterviewRoomPage interviewId="synthetic" />);
  try {
    fireEvent.click(await screen.findByText("ورود به جلسه"));
    const enable = await screen.findByText("روشن‌کردن دوربین");
    jest.useFakeTimers();
    await act(async () => { fireEvent.click(enable); });
    await act(async () => { await jest.advanceTimersByTimeAsync(6000); });
    expect(screen.getByText(/هنوز تصویری/)).toBeVisible();
    await act(async () => { await jest.advanceTimersByTimeAsync(5000); });
    expect(screen.queryByText(/هنوز تصویری/)).toBeNull();
  } finally { view.unmount(); jest.useRealTimers(); ws.mockRestore(); }
});

async function openConsent() {
  const trigger = await screen.findByRole("button", { name: "بررسی و ثبت تصمیم" });
  fireEvent.click(trigger);
  return trigger;
}

test.each(["success", "failed", "late"])("درخواست مستقیم مجوز گوشی و ارسال مستقل رسانه %s", async mode => {
  const ws = jest.spyOn(window, "WebSocket").mockImplementation(() => ({ close: jest.fn() } as unknown as WebSocket));
  const original = Object.getOwnPropertyDescriptors(navigator);
  Object.defineProperty(navigator, "maxTouchPoints", { configurable: true, value: 5 });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: jest.fn() } });
  const audio = mediaTrack("microphone");
  const video = mediaTrack("camera");
  const localParticipant = Object.assign(participant("candidate-test"), { createTracks: jest.fn() });
  const publishTrack = localParticipant.publishTrack;
  const createTracks = jest.fn().mockResolvedValueOnce([audio]).mockResolvedValueOnce([video]);
  const connection = {
    on: jest.fn(), connect: jest.fn(), disconnect: jest.fn(),
    off: jest.fn(), remoteParticipants: new Map(), localParticipant,
  };
  localParticipant.createTracks = createTracks;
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
  const localParticipant = participant("candidate-test");
  const mic = localParticipant.setMicrophoneEnabled, camera = localParticipant.setCameraEnabled;
  const localVideo = mediaTrack("camera");
  const attach = localVideo.attach;
  camera.mockImplementation(async () => localParticipant.publishTrack(localVideo));
  const device = kind === "mic" ? mic : camera;
  device.mockRejectedValueOnce({ name: "NotAllowedError" });
  const connection = {
    on: (key: string, handler: () => void) => { listeners[key] = handler; },
    connect: jest.fn(), disconnect: jest.fn(), startAudio: jest.fn(), startVideo: jest.fn(),
    canPlaybackAudio: false, canPlaybackVideo: true,
    localParticipant, remoteParticipants: new Map(), off: jest.fn(),
  };
  jest.mocked(Room).mockImplementationOnce(() => connection as unknown as Room);
  jest.mocked(apiRequest).mockResolvedValueOnce(state).mockResolvedValueOnce({ state, token: "test", server_url: "wss://example.test" });
  try {
    render(<InterviewRoomPage interviewId="synthetic" />);
    fireEvent.click(await screen.findByRole("button", { name: "ورود به جلسه" }));
    const control = await screen.findByText(kind === "mic" ? "روشن‌کردن میکروفون" : "روشن‌کردن دوربین");
    if (kind === "mic") {
      fireEvent.click(screen.getByText("روشن‌کردن دوربین"));
      await screen.findByText("قطع دوربین");
    }
    fireEvent.click(control);
    await screen.findByText(new RegExp(`دسترسی به .*${code}`));
    const remote = document.createElement("video");
    const peer = participant("interviewer-test");
    const remoteVideo = mediaTrack("camera");
    remoteVideo.attach.mockReturnValue(remote);
    await peer.publishTrack(remoteVideo);
    connection.remoteParticipants.set(peer.identity, peer);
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

describe("اتصال و رسانهٔ اتاق مصاحبه", () => {
  const request = jest.mocked(apiRequest);
  const original = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
  const button = (name: string) => screen.getByRole("button", { name });
  const click = (name: string) => fireEvent.click(button(name));
  const channel = { close: jest.fn(), onmessage: null as null | ((event: MessageEvent) => void) };
  beforeEach(() => {
    jest.spyOn(window, "WebSocket").mockImplementation(() => channel as unknown as WebSocket);
    jest.spyOn(window, "confirm").mockReturnValue(true);
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
      getDisplayMedia: jest.fn(), getUserMedia: jest.fn(),
      enumerateDevices: async () => [
        { kind: "audioinput", deviceId: "a7", label: "ورودی صدا" },
        { kind: "videoinput", deviceId: "v8", label: "ورودی تصویر" },
      ],
    } });
  });
  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
    if (original) Object.defineProperty(navigator, "mediaDevices", original);
    else Reflect.deleteProperty(navigator, "mediaDevices");
  });

  function connection() {
    const listeners = new Map<string, () => void>();
    const localParticipant = participant("candidate-local");
    const instance = {
      localParticipant, remoteParticipants: new Map<string, ReturnType<typeof participant>>(),
      on: jest.fn((name: string, handler: () => void) => listeners.set(name, handler)),
      off: jest.fn((name: string) => listeners.delete(name)),
      connect: jest.fn().mockResolvedValue(undefined),
      disconnect: jest.fn(async () => localParticipant.publications.forEach(pub => pub.track.stop())),
      emit: (name: string) => act(() => { listeners.get(name)?.(); }),
    };
    jest.mocked(Room).mockImplementationOnce(() => instance as unknown as Room);
    return instance;
  }

  async function setupRoom(role = "candidate", status = "pending") {
    const instance = connection();
    const snapshot = { ...state, role, consent_status: status };
    request.mockResolvedValueOnce(snapshot).mockResolvedValueOnce({ state: snapshot, server_url: "wss://example.test", token: "first" });
    const view = render(<InterviewRoomPage interviewId="call" />);
    await screen.findByText("ورودی تصویر");
    await waitFor(() => expect(button("ورود به جلسه")).toBeEnabled());
    return { ...instance, ...view };
  }

  async function enter() {
    click("ورود به جلسه");
    await screen.findByText("به جلسه متصل هستید.");
  }

  test("یک اتصال با مجوز سرور، بدون روشن شدن خودکار دستگاه‌ها", async () => {
    const view = await setupRoom();
    let finish!: () => void;
    view.connect.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }));
    const trigger = button("ورود به جلسه");
    fireEvent.click(trigger);
    fireEvent.click(trigger);
    expect(screen.getByText("در حال اتصال به اتاق مصاحبه…")).toBeVisible();
    await waitFor(() => expect(view.connect).toHaveBeenCalledWith("wss://example.test", "first"));
    expect(Room).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenLastCalledWith("/interview-rooms/call/join", { method: "POST" });
    await act(async () => finish());
    expect(view.localParticipant.setCameraEnabled).not.toHaveBeenCalled();
    expect(view.localParticipant.setMicrophoneEnabled).not.toHaveBeenCalled();
    expect(screen.getByRole("group", { name: "کنترل‌های تماس" })).toBeVisible();
    expect(screen.queryByText("پایان جلسه برای همه")).toBeNull();
    expect(screen.queryByText(/تحلیل زنده|شاخص عملکرد|گزارش منابع انسانی/)).toBeNull();
    expect(button("اشتراک صفحه")).toBeDisabled();
    expect(button("اشتراک صفحه")).toHaveAccessibleDescription(/مجوز اشتراک/);
    view.unmount();
    expect(view.disconnect).toHaveBeenCalledWith(true);
    expect(view.off).toHaveBeenCalledTimes(view.on.mock.calls.length);
    expect(channel.close).toHaveBeenCalled();
  });

  test("انتخاب‌های لابی، قطع و وصل واقعی و هماهنگی با رویدادهای انتشار", async () => {
    const { localParticipant: local, emit } = await setupRoom();
    fireEvent.change(screen.getByLabelText("انتخاب دوربین"), { target: { value: "v8" } });
    fireEvent.change(screen.getByLabelText("انتخاب میکروفون"), { target: { value: "a7" } });
    const stop = jest.fn();
    jest.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValueOnce({ getTracks: () => [{ stop }] } as unknown as MediaStream);
    jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    fireEvent.click(screen.getByTestId("camera-preview-toggle"));
    await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
    await enter();
    expect(stop).toHaveBeenCalledTimes(1);
    for (const [label, source, id, action] of [
      ["دوربین", "camera", "v8", local.setCameraEnabled],
      ["میکروفون", "microphone", "a7", local.setMicrophoneEnabled],
    ] as const) {
      click("روشن‌کردن " + label);
      await screen.findByText("قطع " + label);
      expect(action).toHaveBeenCalledWith(true, { deviceId: { exact: id } });
      expect(button("قطع " + label)).toHaveAttribute("aria-pressed", "true");
      local.publications.get(source)!.isMuted = true;
      emit("TrackMuted");
      expect(button("روشن‌کردن " + label)).toHaveAttribute("aria-pressed", "false");
      local.publications.get(source)!.isMuted = false;
      emit("TrackUnmuted");
      click("قطع " + label);
      await screen.findByText("روشن‌کردن " + label);
      expect(action).toHaveBeenLastCalledWith(false, { deviceId: { exact: id } });
    }
  });

  test("ورود، دریافت صدا و تصویر، ارائه، قطع انتشار و خروج طرف مقابل", async () => {
    const { remoteParticipants, emit, container } = await setupRoom("interviewer");
    await enter();
    expect(screen.getByText(/در انتظار ورود کارجو/)).toBeVisible();
    const peer = participant("candidate-x", "سارا");
    remoteParticipants.set(peer.identity, peer);
    emit("ParticipantConnected");
    expect(screen.getByText("سارا · کارجو")).toBeVisible();
    const audio = mediaTrack("microphone"), video = mediaTrack("camera"), share = mediaTrack("screen_share");
    await peer.publishTrack(audio);
    await peer.publishTrack(video);
    emit("track");
    expect(container.querySelector("audio")).toHaveAccessibleName("صدای سارا · کارجو");
    expect(container.querySelector("video")?.playsInline).toBe(true);
    await peer.publishTrack(share);
    emit("track");
    expect(screen.getByText("صفحهٔ سارا · کارجو")).toBeVisible();
    expect(audio.attach).toHaveBeenCalledTimes(1);
    peer.publications.delete("screen_share");
    emit("TrackUnsubscribed");
    expect(share.detach).toHaveBeenCalled();
    peer.publications.delete("camera");
    emit("TrackUnpublished");
    expect(container.querySelector("video")).toBeNull();
    remoteParticipants.clear();
    emit("ParticipantDisconnected");
    expect(audio.detach).toHaveBeenCalled();
    expect(screen.queryByText("سارا · کارجو")).toBeNull();
  });

  test.each(["candidate", "interviewer"])("مجوز تصویر صفحه بدون صدای سیستم برای %s", async role => {
    const { localParticipant: local, emit } = await setupRoom(role);
    const camera = Track.sourceToProto(Track.Source.Camera);
    const microphone = Track.sourceToProto(Track.Source.Microphone);
    const screenVideo = Track.sourceToProto(Track.Source.ScreenShare);
    const screenAudio = Track.sourceToProto(Track.Source.ScreenShareAudio);
    local.permissions.canPublishSources = [camera, microphone, screenAudio];
    await enter();
    expect(button("اشتراک صفحه")).toBeDisabled();
    click("اشتراک صفحه");
    expect(local.setScreenShareEnabled).not.toHaveBeenCalled();
    local.permissions.canPublishSources = [camera, microphone, screenVideo];
    emit("ParticipantPermissionsChanged");
    expect(button("اشتراک صفحه")).toBeEnabled();
    click("اشتراک صفحه");
    await waitFor(() => expect(button("توقف اشتراک صفحه")).toBeEnabled());
    expect(local.setScreenShareEnabled).toHaveBeenCalledWith(true, { audio: false });
    click("توقف اشتراک صفحه");
    await waitFor(() => expect(button("اشتراک صفحه")).toBeEnabled());
    expect(local.setScreenShareEnabled).toHaveBeenCalledWith(false, { audio: false });
    local.permissions.canPublish = false;
    emit("ParticipantPermissionsChanged");
    expect(button("اشتراک صفحه")).toBeDisabled();
  });

  test.each(["NotAllowedError", "AbortError", "PublishError"])("خطای اشتراک و بازیابی %s", async name => {
    const { localParticipant: local, emit, unmount } = await setupRoom();
    local.permissions.canPublishSources.push(3);
    await enter();
    local.setScreenShareEnabled.mockRejectedValueOnce({ name });
    click("اشتراک صفحه");
    await screen.findByRole("alert");
    expect(button("اشتراک صفحه")).toHaveAttribute("aria-pressed", "false");
    const share = button("اشتراک صفحه");
    fireEvent.click(share);
    expect(share).toBeDisabled();
    fireEvent.click(share);
    expect(local.setScreenShareEnabled).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(button("توقف اشتراک صفحه")).toBeEnabled());
    expect(local.setScreenShareEnabled).toHaveBeenCalledWith(true, { audio: false });
    expect(screen.getByText(/صفحهٔ شما در حال اشتراک/)).toBeVisible();
    click("توقف اشتراک صفحه");
    await screen.findByText("اشتراک صفحه");
    expect(local.setScreenShareEnabled).toHaveBeenCalledWith(false, { audio: false });
    click("اشتراک صفحه");
    await waitFor(() => expect(button("توقف اشتراک صفحه")).toBeEnabled());
    local.publications.delete("screen_share");
    emit("LocalTrackUnpublished");
    expect(button("اشتراک صفحه")).toHaveAttribute("aria-pressed", "false");
    click("اشتراک صفحه");
    await waitFor(() => expect(button("توقف اشتراک صفحه")).toBeEnabled());
    const track = local.publications.get("screen_share")!.track;
    unmount();
    expect(track.stop).toHaveBeenCalled();
    expect(track.detach).toHaveBeenCalled();
  });

  test("مرورگر بدون قابلیت اشتراک صفحه", async () => {
    const { localParticipant } = await setupRoom();
    localParticipant.permissions.canPublishSources.push(3);
    Reflect.deleteProperty(navigator.mediaDevices, "getDisplayMedia");
    await enter();
    expect(button("اشتراک صفحه")).toBeDisabled();
    expect(screen.getByText(/اشتراک صفحه در این مرورگر/)).toBeVisible();
  });

  test("زمان اتصال از ساعت محاسبه می‌شود و هنگام بازیابی از نو شروع نمی‌شود", async () => {
    const { emit, unmount } = await setupRoom();
    jest.useFakeTimers();
    await enter();
    const start = Date.now();
    emit("SignalReconnecting");
    emit("Reconnecting");
    expect(screen.getByText(/در حال اتصال مجدد/)).toBeVisible();
    expect(button("روشن‌کردن دوربین")).toBeDisabled();
    expect(screen.queryByText("ورود به جلسه")).toBeNull();
    act(() => { jest.setSystemTime(start + 3660000); jest.advanceTimersByTime(1000); });
    expect(screen.getByRole("timer")).toHaveTextContent("۰۱:۰۱:۰۱");
    emit("Reconnected");
    expect(screen.getByRole("timer")).toHaveTextContent("۰۱:۰۱:۰۱");
    expect(Room).toHaveBeenCalledTimes(1);
    unmount();
    expect(jest.getTimerCount()).toBe(0);
  });

  test.each(["failed", "disconnected"])("ورود دوباره با مجوز تازه پس از %s", async mode => {
    const first = await setupRoom();
    if (mode === "failed") {
      first.connect.mockRejectedValueOnce(new Error());
      click("ورود به جلسه");
    } else {
      await enter();
      first.emit("Disconnected");
    }
    await screen.findByText("تلاش دوباره برای ورود");
    const second = connection();
    request.mockResolvedValueOnce({ state, token: "second", server_url: "wss://example.test" });
    click("تلاش دوباره برای ورود");
    await screen.findByText("به جلسه متصل هستید.");
    expect(second.connect).toHaveBeenCalledWith("wss://example.test", "second");
    expect(first.disconnect).toHaveBeenCalledTimes(1);
  });

  test("رضایت با ضبط فعال تفاوت دارد و تغییرات سرور اعمال می‌شود", async () => {
    await setupRoom("candidate", "accepted");
    await enter();
    expect(screen.getByText(/وضعیت ضبط غیرفعال/)).toBeVisible();
    const send = (consent_status: string, recording_status: string) => act(() => {
      channel.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ ...state, consent_status, recording_status }) }));
    });
    send("accepted", "recording");
    expect(screen.getByText(/وضعیت ضبط در حال ضبط/)).toBeVisible();
    send("withdrawn", "stopping");
    expect(screen.getByText(/رضایت ضبط و تحلیل لغو شده/)).toBeVisible();
    expect(screen.getByText(/در حال توقف/)).toBeVisible();
    send("declined", "idle");
    expect(screen.getByText(/ادامه بدون ضبط و تحلیل ثبت شده/)).toBeVisible();
    expect(screen.queryByText(/وضعیت ضبط در حال ضبط/)).toBeNull();
  });

  test("انصراف از خروج، خروج محلی و پایان مجاز جلسه", async () => {
    const first = await setupRoom();
    await enter();
    jest.mocked(window.confirm).mockReturnValueOnce(false);
    click("خروج از اتاق");
    expect(first.disconnect).not.toHaveBeenCalled();
    click("خروج از اتاق");
    expect(first.disconnect).toHaveBeenCalledWith(true);
    expect(request).toHaveBeenCalledTimes(2);
    first.unmount();
    const second = await setupRoom("interviewer");
    await enter();
    request.mockResolvedValueOnce({ ...state, role: "interviewer", can_join: false });
    click("پایان جلسه برای همه");
    await screen.findByText("ورود به جلسه");
    expect(request).toHaveBeenLastCalledWith("/interview-rooms/call/end", { method: "POST" });
    expect(second.disconnect).toHaveBeenCalledWith(true);
    expect(button("ورود به جلسه")).toBeDisabled();
  });

  test("خروج پیش از پایان انتشار صفحه، جریان دیرهنگام را آزاد می‌کند", async () => {
    const { localParticipant: local } = await setupRoom();
    local.permissions.canPublishSources.push(3);
    await enter();
    const track = mediaTrack("screen_share");
    let finish!: () => void;
    local.setScreenShareEnabled.mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ track, isMuted: false });
    }));
    click("اشتراک صفحه");
    click("خروج از اتاق");
    await act(async () => finish());
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("heading", { name: "آمادگی برای مصاحبه" })).toHaveFocus();
    expect(screen.queryByRole("timer")).toBeNull();
  });

  test("پایان جلسه از سمت سرور و حذف شنونده‌ها", async () => {
    const view = await setupRoom();
    await enter();
    expect(screen.getByRole("heading", { name: /اتاق مصاحبه/ })).toHaveFocus();
    act(() => channel.onmessage?.(new MessageEvent("message", {
      data: JSON.stringify({ ...state, can_join: false }),
    })));
    expect(view.disconnect).toHaveBeenCalledWith(true);
    expect(channel.onmessage).toBeNull();
    expect(button("ورود به جلسه")).toBeDisabled();
    expect(screen.queryByRole("timer")).toBeNull();
  });

  test("پاسخ دیرهنگام ورود پس از خروج از صفحه به تماس متصل نمی‌شود", async () => {
    const view = await setupRoom();
    click("ورود به جلسه");
    view.unmount();
    await act(async () => {});
    expect(view.connect).not.toHaveBeenCalled();
    expect(view.disconnect).toHaveBeenCalledTimes(1);
  });
});

test("بازکردن صفحه دوربین و تماس را خودکار شروع نمی‌کند", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  render(<InterviewRoomPage interviewId="synthetic" />);
  expect(await screen.findByRole("button", { name: "ورود به جلسه" })).toBeEnabled();
  expect(Room).not.toHaveBeenCalled();
  expect(apiRequest).toHaveBeenCalledTimes(1);
});

test("لابی راست‌به‌چپ یک پیش‌نمایش، دو ورودی و بخش‌های نام‌گذاری‌شده دارد", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  const { container } = render(<InterviewRoomPage interviewId="lobby-ui" />);
  const title = await screen.findByRole("heading", { name: "آمادگی برای مصاحبه" });
  expect(title.closest("section")).toHaveAttribute("dir", "rtl");
  expect(screen.getByRole("region", { name: "تنظیمات صدا و تصویر" })).toContainElement(screen.getByTestId("camera-preview-video"));
  expect(container.querySelectorAll("video")).toHaveLength(1);
  expect(screen.getAllByRole("combobox")).toHaveLength(2);
  expect(screen.getByRole("region", { name: "کیفیت شبکه" })).toContainElement(screen.getByRole("button", { name: "آزمایش شبکه" }));
  expect(screen.getByRole("group", { name: "رضایت اختیاری ضبط و تحلیل" })).toBeVisible();
});

test("در زمان بارگذاری و ممنوعیت ورود، وضعیت واقعی جلسه اعلام می‌شود", async () => {
  jest.mocked(apiRequest).mockResolvedValueOnce({ ...state, role: "interviewer", can_join: false });
  render(<InterviewRoomPage interviewId="lobby-loading" />);
  expect(screen.getByText("در حال دریافت اطلاعات جلسه…")).toHaveAttribute("role", "status");
  expect(await screen.findByText(/مصاحبه‌کننده · ورود به جلسه فعلاً امکان‌پذیر نیست/)).toBeVisible();
  expect(screen.getByRole("button", { name: "ورود به جلسه" })).toBeDisabled();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("رضایت ضبط تنها با انتخاب هر دو گزینه ارسال می‌شود", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  render(<InterviewRoomPage interviewId="synthetic" />);
  await openConsent();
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

describe("تصمیم ضبط و تحلیل", () => {
  const api = jest.mocked(apiRequest);
  const button = (name: string) => screen.getByRole("button", { name });
  const accept = () => {
    screen.getAllByRole("checkbox").forEach(box => fireEvent.click(box));
    fireEvent.click(button("ثبت رضایت"));
  };
  function lobby(consent_status = "pending", role = "candidate") {
    api.mockResolvedValueOnce({ ...state, role, consent_status });
    return render(<InterviewRoomPage interviewId="decision" />);
  }

  test("انتخاب‌های مستقل، گردش تمرکز و بستن بدون تصمیم", async () => {
    lobby();
    const trigger = await openConsent();
    const dialog = screen.getByRole("dialog", { name: "رضایت ضبط و تحلیل هوش مصنوعی" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAccessibleDescription(/ورود بدون رضایت آزاد است/);
    expect(screen.getByRole("heading", { name: "رضایت ضبط و تحلیل هوش مصنوعی" })).toHaveFocus();
    const recording = screen.getByRole("checkbox", { name: /با ضبط/ });
    const analysis = screen.getByRole("checkbox", { name: /با تحلیل/ });
    expect(recording).not.toBeChecked();
    expect(analysis).not.toBeChecked();
    fireEvent.click(analysis);
    expect(analysis).toBeChecked();
    expect(recording).not.toBeChecked();
    expect(button("ثبت رضایت")).toBeDisabled();
    const first = button("بستن پنجره رضایت"), last = button("انصراف");
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(first).toHaveFocus();
    fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();
    fireEvent.keyDown(last, { key: "Escape" });
    expect(trigger).toHaveFocus();
    for (const action of ["انصراف", "بستن پنجره رضایت"]) {
      fireEvent.click(trigger);
      screen.getAllByRole("checkbox").forEach(box => expect(box).not.toBeChecked());
      fireEvent.click(button(action));
      expect(screen.queryByRole("dialog")).toBeNull();
    }
    expect(api).toHaveBeenCalledTimes(1);
    expect(button("ورود به جلسه")).toBeEnabled();
  });

  test("فقط پاسخ سرور رضایت را تأیید می‌کند و درخواست تکراری ارسال نمی‌شود", async () => {
    lobby();
    const trigger = await openConsent();
    let finish!: () => void;
    api.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ ...state, consent_status: "accepted" }); }));
    accept();
    expect(button("ثبت رضایت")).toBeDisabled();
    expect(button("ادامه بدون ضبط")).toBeDisabled();
    fireEvent.click(button("ثبت رضایت"));
    expect(api).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("رضایت ضبط و تحلیل ثبت شده است.")).toBeNull();
    await act(async () => finish());
    expect(screen.getByText("رضایت ضبط و تحلیل ثبت شده است.")).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  test("خطای ثبت انتخاب‌ها را حفظ می‌کند و تلاش دوباره موفق می‌شود", async () => {
    lobby();
    await openConsent();
    api.mockRejectedValueOnce(new Error()).mockResolvedValueOnce({ ...state, consent_status: "accepted" });
    accept();
    expect(await screen.findByRole("alert")).toHaveTextContent("ثبت تصمیم تأیید نشد");
    expect(screen.getByText("هنوز تصمیمی ثبت نشده است.")).toBeVisible();
    screen.getAllByRole("checkbox").forEach(box => expect(box).toBeChecked());
    fireEvent.click(button("ثبت رضایت"));
    await screen.findByText("رضایت ضبط و تحلیل ثبت شده است.");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(api).toHaveBeenCalledTimes(3);
  });

  test.each([
    ["pending", "ادامه بدون ضبط", "declined", "ادامه بدون ضبط و تحلیل ثبت شده است."],
    ["accepted", "لغو رضایت و توقف ضبط", "withdrawn", "رضایت ضبط و تحلیل لغو شده است."],
  ])("ثبت تصمیم منفی از وضعیت %s", async (initial, action, result, message) => {
    lobby(initial);
    if (initial === "pending") {
      await openConsent();
      fireEvent.click(screen.getAllByRole("checkbox")[0]);
    } else {
      await screen.findByText("رضایت ضبط و تحلیل ثبت شده است.");
      fireEvent.click(button("مشاهدهٔ جزئیات رضایت"));
    }
    api.mockResolvedValueOnce({ ...state, consent_status: result });
    fireEvent.click(button(action));
    await screen.findByText(message);
    expect(api).toHaveBeenLastCalledWith("/interview-rooms/decision/consent", {
      method: "POST", body: JSON.stringify({ recording: false, ai_analysis: false, version: state.consent_version }),
    });
    expect(button("ورود به جلسه")).toBeEnabled();
    fireEvent.click(button("مشاهدهٔ جزئیات رضایت"));
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText("ثبت رضایت")).toBeNull();
  });

  test("مصاحبه‌کننده فقط وضعیت رضایت را می‌بیند", async () => {
    lobby("accepted", "interviewer");
    await screen.findByText("رضایت ضبط و تحلیل ثبت شده است.");
    expect(screen.queryByRole("button", { name: /رضایت|ثبت تصمیم/ })).toBeNull();
  });

  test("پاسخ دیرهنگام درخواست قبلی روی جلسه تازه اثر ندارد", async () => {
    const view = lobby();
    await openConsent();
    let finish!: () => void;
    api.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ ...state, consent_status: "accepted" }); }));
    accept();
    api.mockResolvedValueOnce({ ...state, consent_status: "declined" });
    view.rerender(<InterviewRoomPage interviewId="other" />);
    await screen.findByText("ادامه بدون ضبط و تحلیل ثبت شده است.");
    await act(async () => finish());
    expect(screen.getByText("ادامه بدون ضبط و تحلیل ثبت شده است.")).toBeVisible();
  });
});

test("camera preview stops tracks and clears the video stream", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  const track = { stop: jest.fn() };
  const stream = { getTracks: () => [track] } as unknown as MediaStream;
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: jest.fn().mockResolvedValue(stream) } });
  jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  render(<InterviewRoomPage interviewId="camera-preview" />);
  fireEvent.click(await screen.findByTestId("camera-preview-toggle"));
  const video = await screen.findByTestId("camera-preview-video") as HTMLVideoElement;
  await waitFor(() => expect(video.srcObject).toBe(stream));
  fireEvent.click(screen.getByTestId("camera-preview-toggle"));
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(video.srcObject).toBeNull();
});

test("late camera resolution after unmount stops tracks without attaching", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  let resolve!: (stream: MediaStream) => void;
  const getUserMedia = jest.fn().mockImplementation(() => new Promise<MediaStream>(r => { resolve = r; }));
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
  const track = { stop: jest.fn() };
  const stream = { getTracks: () => [track] } as unknown as MediaStream;
  const view = render(<InterviewRoomPage interviewId="camera-late" />);
  fireEvent.click(await screen.findByTestId("camera-preview-toggle"));
  const video = await screen.findByTestId("camera-preview-video") as HTMLVideoElement;
  view.unmount();
  await act(async () => { resolve(stream); });
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(video.srcObject).not.toBe(stream);
});

test("camera permission error can be retried successfully", async () => {
  jest.mocked(apiRequest).mockResolvedValue(state);
  const stream = { getTracks: () => [{ stop: jest.fn() }] } as unknown as MediaStream;
  const getUserMedia = jest.fn().mockRejectedValueOnce({ name: "NotAllowedError" }).mockResolvedValueOnce(stream);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
  jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  render(<InterviewRoomPage interviewId="camera-retry" />);
  const toggle = await screen.findByTestId("camera-preview-toggle");
  fireEvent.click(toggle);
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("camera-preview-toggle"));
  await waitFor(() => expect((screen.getByTestId("camera-preview-video") as HTMLVideoElement).srcObject).toBe(stream));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

describe("آزمایش میکروفون لابی", () => {
  const start = () => screen.getByRole("button", { name: "شروع آزمایش میکروفون" });
  const stop = () => screen.findByRole("button", { name: "توقف آزمایش میکروفون" });
  const meter = () => screen.getByRole("meter", { name: "سطح صدای میکروفون" });
  const originals = [
    [window, "AudioContext"], [navigator, "mediaDevices"], [navigator, "maxTouchPoints"],
  ] as const;
  const descriptors = originals.map(([target, key]) => Object.getOwnPropertyDescriptor(target, key));

  afterEach(() => {
    jest.restoreAllMocks();
    originals.forEach(([target, key], index) => {
      const descriptor = descriptors[index];
      if (descriptor) Object.defineProperty(target, key, descriptor);
      else Reflect.deleteProperty(target, key);
    });
  });

  function setup(devices = {}) {
    jest.mocked(apiRequest).mockResolvedValue(state);
    const tracks = [{ stop: jest.fn() }, { stop: jest.fn() }];
    const stream = { getTracks: () => tracks };
    const getUserMedia = jest.fn().mockResolvedValue(stream);
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia, ...devices } });
    const source = { connect: jest.fn(), disconnect: jest.fn() };
    const analyser = {
      getFloatTimeDomainData: jest.fn((samples: Float32Array) => samples.fill(0)),
      disconnect: jest.fn(), connect: jest.fn(),
    };
    const context = {
      state: "running", resume: jest.fn(), close: jest.fn().mockResolvedValue(undefined),
      createMediaStreamSource: jest.fn(() => source), createAnalyser: jest.fn(() => analyser),
    };
    const createContext = jest.fn(() => context);
    Object.defineProperty(window, "AudioContext", { configurable: true, value: createContext });
    const frames = jest.spyOn(window, "requestAnimationFrame").mockReturnValue(42);
    const cancel = jest.spyOn(window, "cancelAnimationFrame").mockImplementation(() => undefined);
    const view = render(<InterviewRoomPage interviewId="lobby" />);
    function expectReleased() {
      tracks.forEach(track => expect(track.stop).toHaveBeenCalledTimes(1));
      expect(source.disconnect).toHaveBeenCalledTimes(1);
      expect(analyser.disconnect).toHaveBeenCalledTimes(1);
      expect(context.close).toHaveBeenCalledTimes(1);
    }
    return { view, stream, getUserMedia, source, analyser, context, createContext, frames, cancel, expectReleased };
  }

  test("حالت دکمه‌های تصویر و صدا و جای‌نگهدار با فعال‌سازی هماهنگ هستند", async () => {
    setup();
    jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    const cameraButton = screen.getByTestId("camera-preview-toggle");
    const video = screen.getByTestId("camera-preview-video");
    expect(cameraButton).toHaveAttribute("aria-controls", video.id);
    expect(cameraButton).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("دوربین خاموش است")).toBeVisible();
    expect(video).not.toBeVisible();
    fireEvent.click(cameraButton);
    await waitFor(() => expect(cameraButton).toHaveAttribute("aria-pressed", "true"));
    expect(video).toBeVisible();
    expect(screen.queryByText("دوربین خاموش است")).toBeNull();
    fireEvent.click(cameraButton);
    expect(screen.getByText("دوربین خاموش است")).toBeVisible();
    expect(start()).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(start());
    expect(await stop()).toHaveAttribute("aria-pressed", "true");
  });

  test("ثبت تصمیم دوربین و میکروفون فعال و دستگاه انتخابی را حفظ می‌کند", async () => {
    const { getUserMedia, context, stream } = setup({ enumerateDevices: async () => [
      { kind: "videoinput", label: "دوربین جلسه", deviceId: "video" },
    ] });
    jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    await screen.findByText("دوربین جلسه");
    const selector = screen.getByRole("combobox", { name: "انتخاب دوربین" });
    fireEvent.change(selector, { target: { value: "video" } });
    fireEvent.click(screen.getByTestId("camera-preview-toggle"));
    await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
    fireEvent.click(start());
    await stop();
    await openConsent();
    fireEvent.click(screen.getByText("انصراف"));
    await openConsent();
    jest.mocked(apiRequest).mockResolvedValueOnce({ ...state, consent_status: "declined" });
    fireEvent.click(screen.getByText("ادامه بدون ضبط"));
    await screen.findByText("ادامه بدون ضبط و تحلیل ثبت شده است.");
    expect(selector).toHaveValue("video");
    expect(screen.getByTestId("camera-preview-video")).toHaveProperty("srcObject", stream);
    expect(meter()).toBeVisible();
    expect(getUserMedia).toHaveBeenCalledTimes(2);
    expect(context.close).not.toHaveBeenCalled();
    stream.getTracks().forEach(track => expect(track.stop).not.toHaveBeenCalled());
  });

  test("شروع فقط با کلیک و یک درخواست هنگام انتظار برای مجوز", async () => {
    const { getUserMedia, createContext, stream, context, source, analyser } = setup();
    await screen.findByText("میکروفون غیرفعال است");
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(createContext).not.toHaveBeenCalled();
    const button = start();
    fireEvent.click(button);
    expect(button).toBeDisabled();
    expect(screen.getByText(/در حال آماده‌سازی میکروفون/)).toBeInTheDocument();
    fireEvent.click(button);
    await stop();
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(getUserMedia).toHaveBeenCalledWith({ audio: true, video: false });
    expect(createContext).toHaveBeenCalledTimes(1);
    expect(context.createMediaStreamSource).toHaveBeenCalledWith(stream);
    expect(source.connect).toHaveBeenCalledTimes(1);
    expect(source.connect).toHaveBeenCalledWith(analyser);
    expect(analyser.connect).not.toHaveBeenCalled();
  });

  test("نشانگر با نمونه‌های ورودی تغییر می‌کند و با توقف صفر می‌شود", async () => {
    const { frames, analyser, cancel, expectReleased } = setup();
    fireEvent.click(start());
    const button = await stop();
    expect(meter()).toHaveAttribute("aria-valuenow", "0");
    analyser.getFloatTimeDomainData.mockImplementation(samples => samples.fill(0.1));
    act(() => frames.mock.calls[0][0](16));
    expect(meter()).toHaveAttribute("aria-valuenow", "67");
    fireEvent.click(button);
    expect(meter()).toHaveAttribute("aria-valuenow", "0");
    expectReleased();
    expect(cancel).toHaveBeenCalledWith(42);
    act(() => frames.mock.calls[1][0](32));
    expect(frames).toHaveBeenCalledTimes(2);
  });

  test.each([
    ["NotAllowedError", "اجازهٔ دسترسی"], ["NotFoundError", "پیدا نشد"],
    ["NotReadableError", "برنامه‌های دیگری"], ["AbortError", "راه‌اندازی"],
  ])("خطای %s و تلاش دوباره", async (name, message) => {
    const { getUserMedia, createContext } = setup();
    getUserMedia.mockRejectedValueOnce({ name });
    fireEvent.click(start());
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(createContext).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /تلاش دوباره/ }));
    await screen.findByText("میکروفون فعال است");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(getUserMedia).toHaveBeenCalledTimes(2);
  });

  test("بستن صفحه منابع را آزاد می‌کند", async () => {
    const { view, cancel, expectReleased } = setup();
    fireEvent.click(start());
    await stop();
    view.unmount();
    expectReleased();
    expect(cancel).toHaveBeenCalledWith(42);
  });

  test("پاسخ دیرهنگام پس از خروج بدون ساخت پردازشگر متوقف می‌شود", async () => {
    const { view, stream, getUserMedia, createContext } = setup();
    let resolve!: (value: typeof stream) => void;
    getUserMedia.mockReturnValueOnce(new Promise(r => { resolve = r; }));
    fireEvent.click(start());
    view.unmount();
    await act(async () => { resolve(stream); });
    stream.getTracks().forEach(track => expect(track.stop).toHaveBeenCalledTimes(1));
    expect(createContext).not.toHaveBeenCalled();
  });

  test("توقف هنگام آماده‌سازی پردازشگر مانع شروع دیرهنگام نشانگر می‌شود", async () => {
    const { context, frames, expectReleased } = setup();
    context.state = "suspended";
    let resume!: () => void;
    context.resume.mockReturnValueOnce(new Promise<void>(r => { resume = r; }));
    fireEvent.click(start());
    fireEvent.click(await stop());
    await act(async () => { resume(); });
    expectReleased();
    expect(frames).not.toHaveBeenCalled();
    expect(start()).toBeEnabled();
  });

  test("شروع و توقف آزمایش به تصویر دوربین دست نمی‌زند", async () => {
    const { getUserMedia, expectReleased } = setup();
    const camera = { stop: jest.fn() };
    const video = { getTracks: () => [camera] };
    getUserMedia.mockResolvedValueOnce(video);
    jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    fireEvent.click(screen.getByTestId("camera-preview-toggle"));
    await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
    fireEvent.click(start());
    fireEvent.click(await stop());
    expectReleased();
    expect(camera.stop).not.toHaveBeenCalled();
    expect(screen.getByTestId("camera-preview-video")).toHaveProperty("srcObject", video);
  });

  describe("انتخاب ورودی‌های لابی", () => {
    const list = [
      { kind: "videoinput", deviceId: "v1", label: "" },
      { kind: "videoinput", deviceId: "v2", label: "دوربین دوم" },
      { kind: "audioinput", deviceId: "a1", label: "" },
      { kind: "audioinput", deviceId: "a2", label: "میکروفون دوم" },
      { kind: "audiooutput", deviceId: "out", label: "بلندگو" },
    ];
    const camera = () => screen.getByRole("combobox", { name: "انتخاب دوربین" });
    const mic = () => screen.getByRole("combobox", { name: "انتخاب میکروفون" });
    const choose = (select: HTMLElement, value: string) => fireEvent.change(select, { target: { value } });
    const toggleCamera = () => fireEvent.click(screen.getByTestId("camera-preview-toggle"));
    const preview = () => screen.getByTestId("camera-preview-video") as HTMLVideoElement;
    function inputStream() {
      const track = { stop: jest.fn() };
      return { track, getTracks: () => [track] };
    }
    async function lobby() {
      const events = new EventTarget();
      const enumerateDevices = jest.fn().mockResolvedValue(list);
      const addEventListener = jest.spyOn(events, "addEventListener");
      const removeEventListener = jest.spyOn(events, "removeEventListener");
      const controls = setup({ enumerateDevices, addEventListener: events.addEventListener.bind(events),
        removeEventListener: events.removeEventListener.bind(events) });
      jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
      await screen.findByText("دوربین دوم");
      const change = () => act(async () => { events.dispatchEvent(new Event("devicechange")); });
      return { ...controls, enumerateDevices, change, addEventListener, removeEventListener };
    }

    test("فهرست‌ها جدا هستند و انتخاب غیرفعال فقط شناسه را نگه می‌دارد", async () => {
      const { getUserMedia } = await lobby();
      expect(camera()).toHaveValue("");
      expect(mic()).toHaveValue("");
      expect(camera()).toHaveTextContent("دوربین ۱");
      expect(mic()).toHaveTextContent("میکروفون ۱");
      expect(camera()).not.toHaveTextContent("میکروفون دوم");
      expect(screen.queryByText("بلندگو")).toBeNull();
      choose(camera(), "v1");
      choose(mic(), "a2");
      expect(getUserMedia).not.toHaveBeenCalled();
      toggleCamera();
      expect(getUserMedia).toHaveBeenNthCalledWith(1, { video: { deviceId: { exact: "v1" } }, audio: false });
      await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
      fireEvent.click(start());
      await stop();
      expect(getUserMedia).toHaveBeenNthCalledWith(2, { audio: { deviceId: { exact: "a2" } }, video: false });
    });

    test("نام پس از مجوز تازه می‌شود و تعویض دوربین به میکروفون دست نمی‌زند", async () => {
      const { getUserMedia, stream, enumerateDevices, context } = await lobby();
      fireEvent.click(start());
      await stop();
      enumerateDevices.mockResolvedValue(list.map(d => d.deviceId === "v1" ? { ...d, label: "دوربین داخلی" } : d));
      const first = inputStream(), second = inputStream();
      getUserMedia.mockResolvedValueOnce(first).mockResolvedValueOnce(second);
      toggleCamera();
      await screen.findByText("دوربین داخلی");
      expect(preview().srcObject).toBe(first);
      choose(camera(), "v2");
      await waitFor(() => expect(preview().srcObject).toBe(second));
      expect(first.track.stop).toHaveBeenCalledTimes(1);
      expect(context.close).not.toHaveBeenCalled();
      stream.getTracks().forEach(track => expect(track.stop).not.toHaveBeenCalled());
    });

    test("تعویض میکروفون پردازشگر قبل را می‌بندد و نشانگر و دوربین ادامه می‌دهند", async () => {
      const { getUserMedia, expectReleased, createContext, context, analyser, cancel } = await lobby();
      const video = inputStream();
      getUserMedia.mockResolvedValueOnce(video);
      toggleCamera();
      await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
      fireEvent.click(start());
      await stop();
      const next = inputStream();
      getUserMedia.mockResolvedValueOnce(next);
      const nextAnalyser = { ...analyser, getFloatTimeDomainData: jest.fn((data: Float32Array) => data.fill(1)) };
      createContext.mockReturnValueOnce({ ...context, createAnalyser: jest.fn(() => nextAnalyser) });
      choose(mic(), "a1");
      await stop();
      expectReleased();
      expect(cancel).toHaveBeenCalledWith(42);
      expect(context.createMediaStreamSource).toHaveBeenLastCalledWith(next);
      expect(meter()).toHaveAttribute("aria-valuenow", "100");
      expect(preview().srcObject).toBe(video);
      expect(video.track.stop).not.toHaveBeenCalled();
    });

    test("قطع ورودی انتخابی و حذف شنونده هنگام خروج", async () => {
      const { view, change, enumerateDevices, expectReleased, getUserMedia, addEventListener, removeEventListener } = await lobby();
      choose(mic(), "a2");
      fireEvent.click(start());
      await stop();
      enumerateDevices.mockResolvedValue(list.filter(d => d.deviceId !== "a2"));
      await change();
      expectReleased();
      expect(mic()).toHaveValue("a2");
      expect(screen.getByRole("alert")).toHaveTextContent("قطع شد");
      expect(getUserMedia).toHaveBeenCalledTimes(1);
      view.unmount();
      expect(removeEventListener).toHaveBeenCalledWith("devicechange", addEventListener.mock.calls[0][1]);
    });

    test.each(["video", "audio"])("تعویض سریع %s فقط آخرین درخواست را فعال می‌کند", async kind => {
      const { getUserMedia, createContext, view } = await lobby();
      const video = kind === "video";
      const select = video ? camera() : mic();
      const late = inputStream(), latest = inputStream();
      let resolve!: (value: typeof late) => void;
      getUserMedia.mockReturnValueOnce(new Promise(r => { resolve = r; })).mockResolvedValueOnce(latest);
      if (video) toggleCamera();
      else fireEvent.click(start());
      choose(select, video ? "v1" : "a1");
      choose(select, video ? "v2" : "a2");
      expect(getUserMedia).toHaveBeenCalledTimes(1);
      await act(async () => { resolve(late); });
      expect(late.track.stop).toHaveBeenCalledTimes(1);
      expect(getUserMedia).toHaveBeenCalledTimes(2);
      expect(getUserMedia.mock.calls[1][0][kind]).toEqual({ deviceId: { exact: video ? "v2" : "a2" } });
      if (video) expect(preview().srcObject).toBe(latest);
      else expect(createContext).toHaveBeenCalledTimes(1);
      view.unmount();
      expect(latest.track.stop).toHaveBeenCalledTimes(1);
    });

    test("خطای تعویض دوربین به ورودی دیگری نمی‌رود", async () => {
      const { getUserMedia } = await lobby();
      toggleCamera();
      await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
      getUserMedia.mockRejectedValueOnce({ name: "OverconstrainedError" });
      choose(camera(), "v2");
      expect(await screen.findByRole("alert")).toHaveTextContent("دوربین پیدا نشد");
      expect(preview().srcObject).toBeNull();
      expect(camera()).toHaveValue("v2");
      expect(getUserMedia).toHaveBeenCalledTimes(2);
    });

    test("خطای دریافت فهرست و نادیده گرفتن نتیجهٔ قدیمی", async () => {
      const { enumerateDevices, change } = await lobby();
      enumerateDevices.mockRejectedValueOnce(new Error());
      await change();
      expect(screen.getByText(/دریافت فهرست دستگاه‌ها انجام نشد/)).toBeInTheDocument();
      let resolve!: (value: typeof list) => void;
      enumerateDevices.mockReturnValueOnce(new Promise(r => { resolve = r; })).mockResolvedValueOnce([]);
      await change();
      await change();
      await act(async () => { resolve(list); });
      expect(screen.queryByText("دوربین دوم")).toBeNull();
      expect(screen.queryByText(/دریافت فهرست دستگاه‌ها انجام نشد/)).toBeNull();
    });
  });

  describe("سنجش شبکه در لابی", () => {
    const originalFetch = Object.getOwnPropertyDescriptor(window, "fetch");
    const request = jest.mocked(apiRequest);
    const run = () => screen.getByRole("button", { name: "آزمایش شبکه" });
    const repeat = () => screen.findByRole("button", { name: "تکرار آزمایش شبکه" });
    const signals = () => request.mock.calls.filter(([path]) => path === "/health")
      .map(([, options]) => options!.signal!);

    beforeEach(() => {
      Object.defineProperty(window, "fetch", { configurable: true, value: jest.fn() });
    });
    afterEach(() => {
      jest.useRealTimers();
      if (originalFetch) Object.defineProperty(window, "fetch", originalFetch);
      else Reflect.deleteProperty(window, "fetch");
    });

    function samples(values: number[]) {
      let clock = 0;
      jest.spyOn(performance, "now").mockImplementation(() => clock);
      for (const delay of values) {
        request.mockImplementationOnce(async () => {
          clock += delay;
          return { status: "ok" };
        });
      }
    }

    test.each([
      { times: [120, 80, 100, 90, 110], median: "۱۰۰", range: "۴۰", grade: "خوب" },
      { times: [200, 190, 170, 210, 220], median: "۲۰۰", range: "۵۰", grade: "متوسط" },
      { times: [90, 100, 320, 95, 100], median: "۱۰۰", range: "۲۳۰", grade: "ضعیف" },
      { times: [400, 390, 410, 410, 400], median: "۴۰۰", range: "۲۰", grade: "ضعیف" },
    ])("میانه و دامنه برای $times", async ({ times, median, range, grade }) => {
      setup();
      expect(screen.getByText("هنوز آزمایش نشده است.")).toBeInTheDocument();
      expect(signals()).toHaveLength(0);
      samples(times);
      fireEvent.click(run());
      await repeat();
      expect(screen.getByText(new RegExp("^" + grade + " —"))).toBeInTheDocument();
      expect(screen.getByText("میانهٔ تأخیر رفت‌وبرگشت HTTP: " + median + " میلی‌ثانیه")).toBeInTheDocument();
      expect(screen.getByText("دامنهٔ تغییر تأخیر HTTP: " + range + " میلی‌ثانیه")).toBeInTheDocument();
      expect(signals()).toHaveLength(5);
      expect(request).toHaveBeenCalledWith("/health", expect.objectContaining({ auth: false, cache: "no-store" }));
    });

    test("شروع آفلاین، لغو هنگام قطع اتصال و نادیده گرفتن پاسخ قدیمی", async () => {
      jest.spyOn(navigator, "onLine", "get").mockReturnValue(false);
      setup();
      expect(run()).toBeDisabled();
      fireEvent(window, new Event("online"));
      let finish!: () => void;
      request.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ status: "ok" }); }));
      fireEvent.click(run());
      expect(screen.getByText("در حال آزمایش شبکه…")).toBeInTheDocument();
      fireEvent.click(run());
      expect(signals()).toHaveLength(1);
      fireEvent(window, new Event("offline"));
      expect(signals()[0].aborted).toBe(true);
      expect(screen.getByText(/مرورگر آفلاین است/)).toBeInTheDocument();
      fireEvent(window, new Event("online"));
      samples([40, 40, 40, 40, 40]);
      fireEvent.click(run());
      await repeat();
      await act(async () => finish());
      expect(signals()).toHaveLength(6);
      expect(screen.getByText(/^خوب —/)).toBeInTheDocument();
    });

    test("پایان مهلت، خطای درخواست و پاسخ نامعتبر مانع برآورد بی‌پایه می‌شوند", async () => {
      jest.useFakeTimers();
      setup();
      request.mockReturnValueOnce(new Promise(() => {})).mockRejectedValueOnce(new Error())
        .mockResolvedValueOnce({ status: "error" }).mockResolvedValue({ status: "ok" });
      fireEvent.click(run());
      await act(async () => { jest.advanceTimersByTime(3000); });
      expect(signals()[0].aborted).toBe(true);
      expect(signals()).toHaveLength(5);
      expect(screen.getByText(/سنجش کیفیت در دسترس نیست/)).toBeInTheDocument();
      expect(screen.getByText(/۳ از ۵ .*پایان مهلت: ۱/)).toBeInTheDocument();
      expect(screen.queryByText(/میانهٔ تأخیر/)).toBeNull();
    });

    test("تکرار مستقل و محاسبهٔ میانه فقط از پاسخ‌های موفق", async () => {
      setup();
      request.mockRejectedValueOnce(new Error());
      samples([60, 20, 40, 30, 50, 50, 50, 50, 50]);
      fireEvent.click(run());
      const again = await repeat();
      expect(screen.getByText(/^ضعیف —/)).toBeInTheDocument();
      expect(screen.getByText(/میانهٔ تأخیر.*۳۵ میلی/)).toBeInTheDocument();
      fireEvent.click(again);
      await repeat();
      expect(screen.getByText(/^خوب —/)).toBeInTheDocument();
      expect(signals()).toHaveLength(10);
    });

    test("خروج، درخواست در جریان و شنونده‌های اتصال را حذف می‌کند", async () => {
      const remove = jest.spyOn(window, "removeEventListener");
      const { view } = setup();
      request.mockReturnValueOnce(new Promise(() => {}));
      fireEvent.click(run());
      view.unmount();
      await act(async () => {});
      expect(signals()).toHaveLength(1);
      expect(signals()[0].aborted).toBe(true);
      for (const event of ["online", "offline"]) expect(remove).toHaveBeenCalledWith(event, expect.any(Function));
    });

    test("بدون پشتیبانی مرورگر درخواستی ارسال نمی‌شود", () => {
      Object.defineProperty(window, "fetch", { configurable: true, value: undefined });
      setup();
      expect(run()).toBeDisabled();
      expect(screen.getByText(/از سنجش شبکه پشتیبانی نمی‌کند/)).toBeInTheDocument();
      expect(signals()).toHaveLength(0);
    });

    test("سنجش شبکه تصویر و آزمایش صدای فعال را متوقف نمی‌کند", async () => {
      const { getUserMedia, stream, context } = setup();
      jest.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
      const video = { stop: jest.fn() };
      getUserMedia.mockResolvedValueOnce({ getTracks: () => [video] });
      fireEvent.click(screen.getByTestId("camera-preview-toggle"));
      await screen.findByText("خاموش‌کردن پیش‌نمایش دوربین");
      fireEvent.click(start());
      await stop();
      samples([50, 60, 40, 30, 20]);
      fireEvent.click(run());
      await repeat();
      expect(video.stop).not.toHaveBeenCalled();
      stream.getTracks().forEach(track => expect(track.stop).not.toHaveBeenCalled());
      expect(context.close).not.toHaveBeenCalled();
      expect(getUserMedia).toHaveBeenCalledTimes(2);
    });
  });

  test("ورود به جلسه آزمایش محلی را پایان می‌دهد", async () => {
    const { expectReleased } = setup();
    Object.defineProperty(navigator, "maxTouchPoints", { configurable: true, value: 1 });
    jest.spyOn(window, "WebSocket").mockImplementation(() => ({ close: jest.fn() } as unknown as WebSocket));
    jest.mocked(Room).mockImplementationOnce(() => ({
      on: jest.fn(), off: jest.fn(), connect: jest.fn(), disconnect: jest.fn(),
      localParticipant: participant("candidate-test"), remoteParticipants: new Map(),
    } as unknown as Room));
    jest.mocked(apiRequest).mockResolvedValueOnce({ state, token: "test", server_url: "wss://example.test" });
    fireEvent.click(start());
    await stop();
    fireEvent.click(screen.getByText("ورود به جلسه"));
    await screen.findByText("روشن‌کردن میکروفون");
    expectReleased();
    expect(screen.queryByRole("meter")).not.toBeInTheDocument();
  });
});
