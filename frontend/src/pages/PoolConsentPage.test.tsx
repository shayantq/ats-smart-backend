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

test("لغو رهگیری بدون لغو ایمیل", async () => {
  const request = jest.fn().mockResolvedValue({
    ok: true, json: async () => ({ organization:"شرکت", tracking:true, campaigns:true,
      renewal:true, can_confirm:false, expires_at:"2030-01-01T00:00:00Z", duration:30 }),
  });
  global.fetch = request;
  render(<PoolConsentPage base="/api/v1" token={token} />);
  fireEvent.click(screen.getByRole("button", {name:/بررسی شرایط/}));
  fireEvent.click(await screen.findByRole("button", {name:/توقف ثبت تعامل/}));
  await screen.findByText(/دریافت پیام‌ها تغییری نکرد/);
  expect(request).toHaveBeenLastCalledWith("/api/v1/pool-consent/stop-tracking/",
    expect.objectContaining({body:token,method:"POST"}));
});

test("پیوند نامعتبر به سرور ارسال نمی‌شود", () => {
  global.fetch = jest.fn();
  render(<PoolConsentPage base="/api/v1" token="bad" />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(global.fetch).not.toHaveBeenCalled();
});

test.each([true, false])("تطبیق فقط با انتخاب آگاهانه و لغو مستقل آن %s", async enable => {
  const request = jest.fn().mockResolvedValue({
    ok: true, json: async () => ({
      organization: "شرکت", can_confirm: enable, matching: !enable, renewal: !enable,
      expires_at: "2030-01-01T00:00:00Z", duration: 30,
    }),
  });
  global.fetch = request;
  render(<PoolConsentPage base="/api/v1" token={token} />);
  fireEvent.click(screen.getByRole("button", { name: /بررسی شرایط/ }));
  if (enable) {
    const option = await screen.findByRole("checkbox",{name:/اختیاری — اجازه می‌دهم در همین دوره/});
    expect(option).not.toBeChecked();
    fireEvent.click(option);
    fireEvent.click(screen.getByRole("button", { name: /رضایت می‌دهم/ }));
  } else {
    fireEvent.click(await screen.findByRole("button", { name: /فقط تطبیق/ }));
  }
  await screen.findByText(/ثبت شد|لغو شد/);
  expect(request).toHaveBeenLastCalledWith("/api/v1/pool-consent/" +
    (enable ? "confirm-matching/" : "stop-matching/"), expect.objectContaining({ body: token }));
});
