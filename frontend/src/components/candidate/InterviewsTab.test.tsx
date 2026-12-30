import { screen } from "@testing-library/react";
import { renderWithProviders } from "../../test/renderWithProviders";
import { ApiError, apiRequest } from "../../services/apiClient";
import InterviewsTab from "./InterviewsTab";

jest.mock("../../services/apiClient", () => ({
  ...jest.requireActual("../../services/apiClient"),
  apiRequest: jest.fn(),
}));

test.each([
  [503, "سرویس مصاحبه تصویری فعلاً در دسترس نیست."],
  [403, "دسترسی به مصاحبه‌های تصویری ندارید."],
  [500, "دریافت فهرست مصاحبه‌ها انجام نشد."],
] as const)("پاسخ %i با فهرست بدون دعوت اشتباه نمی‌شود", async (code, message) => {
  jest.mocked(apiRequest).mockRejectedValueOnce(new ApiError("test", code));
  renderWithProviders(<InterviewsTab />);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(/هنوز دعوت/)).not.toBeInTheDocument();
  if (code === 403) expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
