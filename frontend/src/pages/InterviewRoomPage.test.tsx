import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import InterviewRoomPage from "./InterviewRoomPage";
import { apiRequest } from "../services/apiClient";
import { Room } from "livekit-client";

jest.mock("../services/apiClient", () => ({ apiRequest: jest.fn() }));
jest.mock("livekit-client", () => ({ Room: jest.fn(), RoomEvent: {}, Track: { Source: { Camera: "camera" } } }));

const state = { role: "candidate", can_join: true, consent_version: "interview-recording-ai-v1", consent_status: "pending", recording_status: "idle" };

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
