import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { apiRequest } from "../../services/apiClient";
import { integration, base } from "../../services/sourcingApi";
import Sourcing from "./Sourcing";
import ConflictReview from "./ConflictReview";

jest.mock("../../services/apiClient", () => ({ apiRequest: jest.fn() }));
jest.mock("../../store/hooks", () => ({ useAppSelector: () => ({ id: "hr", tenant_id: "one" }) }));
const api = jest.mocked(apiRequest);

function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <Sourcing />
  </QueryClientProvider>);
}

test("پیش‌نمایش شخصی و قطع اتصال بدون نگهداری پروفایل", async () => {
  let connected = true;
  api.mockImplementation(async path => {
    if (path === integration + "status/") return { status: connected ? "connected" : "disconnected", configured: true };
    if (path === integration + "profile/") return { name: "نام آزمایشی" };
    if (path === integration + "disconnect/") { connected = false; return; }
    return { items: [] };
  });
  show();
  fireEvent.click(await screen.findByText("پیش‌نمایش حساب من"));
  expect(await screen.findByText("نام آزمایشی")).toBeInTheDocument();
  fireEvent.click(screen.getByText("قطع اتصال"));
  expect(await screen.findByText("اتصال به لینکدین")).toBeInTheDocument();
  expect(screen.queryByText("نام آزمایشی")).toBeNull();
  expect(api).toHaveBeenCalledWith(integration + "disconnect/", { method: "DELETE" });
});

test("تلاش مجدد و لغو کار در صف", async () => {
  let submits = 0;
  let cancelled = false;
  api.mockImplementation(async path => {
    if (path === integration + "status/") return { status: "disconnected", configured: false };
    if (path.startsWith("/talent-pools/")) return { items: [{ id: "pool", name: "فنی" }] };
    if (path.startsWith(base + "?")) return { items: [] };
    if (path === base) submits++;
    if (path.endsWith("cancel/")) cancelled = true;
    return { job_id: String(submits), kind: "json", state: cancelled ? "erased" : submits === 1 ? "failed" : "queued",
      attempts: 1, can_cancel: true };
  });
  show();
  fireEvent.change(await screen.findByLabelText(/روش ورود/), { target: { value: "json" } });
  fireEvent.change(screen.getByRole("textbox", { name: /داده پروفایل/ }), { target: { value: '{"full_name":"Test"}' } });
  fireEvent.click(screen.getByText("ثبت پروفایل"));
  fireEvent.click(await screen.findByText("تلاش مجدد"));
  fireEvent.click(await screen.findByText("لغو پردازش"));
  await waitFor(() => expect(api).toHaveBeenCalledWith(base + "2/cancel/", { method: "POST" }));
  expect(await screen.findByText("پردازش لغو شد.")).toBeInTheDocument();
});

test("شناسه مشترک با پرونده دیگر را نمی‌توان به مقصد افزود", () => {
  const confirm = jest.fn();
  render(<ConflictReview busy={false} confirm={confirm} conflict={{
    incoming: { fields: ["email", "phone"] }, existing: ["email", "phone"].map(key => ({
      target_id: key, target_type: "registered", fields: [key], reasons: [key], conflicting_fields: [],
    })), revision: "r", multiple: true, blocked: false,
  }} />);
  fireEvent.click(screen.getAllByRole("radio")[0]);
  fireEvent.click(screen.getByRole("checkbox"));
  expect(screen.getByText("تأیید و ادغام")).toBeDisabled();
  expect(screen.queryByText("ورودی جدید")).toBeNull();
  fireEvent.change(screen.getByLabelText("تلفن"), { target: { value: "existing" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByText("تأیید و ادغام"));
  expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ choices: { phone: "existing" }, confirm: true }));
});
