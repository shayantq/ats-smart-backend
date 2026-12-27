import { fireEvent, render, screen } from "@testing-library/react";
import PoolConsentPage from "./PoolConsentPage";

const token = "A".repeat(43);
const original = global.fetch;
afterEach(() => { global.fetch = original; });

test.each([true, false])("تأیید آگاهانه و لغو رضایت، امکان تمدید %s", async (renew) => {
  const request = jest.fn().mockResolvedValue({
    ok: true, json: async () => ({
      organization: "شرکت آزمایشی", purpose: "فرصت‌های شغلی آینده", renewal: true,
      can_confirm: renew, duration: 30, expires_at: "2030-01-01T00:00:00Z", version: "v1",
    }),
  });
  global.fetch = request;
  render(<PoolConsentPage base="/api/v1" token={token} />);
  expect(screen.getByRole("main")).toHaveAttribute("dir", "rtl");
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /بررسی شرایط/ }));
  await screen.findByText("فرصت‌های شغلی آینده");
  expect(request).toHaveBeenCalledTimes(1);
  if (!renew) expect(screen.queryByText(/تمدید می‌کنم/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: renew ? /تمدید می‌کنم/ : /خروج/ }));
  await screen.findByText(/ثبت شد/);
  expect(request).toHaveBeenLastCalledWith("/api/v1/pool-consent/" + (renew ? "confirm/" : "withdraw/"),
    expect.objectContaining({ method: "POST", credentials: "omit", body: token }));
  expect(screen.queryByRole("button")).toBeNull();
});

test("پیوند نامعتبر به سرور ارسال نمی‌شود", () => {
  global.fetch = jest.fn();
  render(<PoolConsentPage base="/api/v1" token="bad" />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(global.fetch).not.toHaveBeenCalled();
});
