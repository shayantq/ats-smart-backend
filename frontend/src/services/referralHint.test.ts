import { ApiError, apiRequest } from "./apiClient";
import {
  activeJob,
  checkedHint,
  chooseJob,
  forgetReferral,
  openEntry,
  publicEntry,
  referralHint,
} from "./referralHint";

jest.mock("./apiClient", () => ({
  ...jest.requireActual("./apiClient"),
  apiRequest: jest.fn(),
}));
const api = jest.mocked(apiRequest);
const job = "11111111-1111-4111-8111-111111111111",
  other = "22222222-2222-4222-8222-222222222222";
const tenant = "33333333-3333-4333-8333-333333333333";
const code = "a".repeat(22),
  next = "b".repeat(22);
function entry(path: string) {
  return publicEntry(new URL(path, location.origin))!;
}
function detail(id = job) {
  return {
    job_id: id,
    tenant_id: tenant,
    title: "آزمون",
    valid_until: new Date(Date.now() + 60000).toISOString(),
  };
}
beforeEach(() => {
  sessionStorage.clear();
  history.replaceState(null, "", "/");
  Object.defineProperty(crypto, "randomUUID", {
    configurable: true,
    value: () => job,
  });
  api.mockReset();
});
test("پیوند عمومی پاک می‌شود و تازه‌سازی شمارنده را افزایش نمی‌دهد", async () => {
  const start = entry("/jobs/" + job + "?src=test&ref=" + code + "#about");
  expect(location.search).toBe("?src=test");
  expect(location.hash).toBe("#about");
  api.mockResolvedValue(detail());
  await openEntry(start);
  await openEntry(entry(location.href));
  expect(api.mock.calls.map(([path]) => path)).toEqual([
    "/referrals/visit/",
    "/referrals/context/",
  ]);
  expect(referralHint()?.code).toBe(code);
  expect(entry("/#ref=" + code).pending?.visit).toBe(start.pending?.visit);
});
test("قطع شبکه شناسهٔ تلاش را نگه می‌دارد", async () => {
  const start = entry("/?ref=" + code);
  api.mockRejectedValueOnce(new Error("offline"));
  await expect(openEntry(start)).rejects.toThrow();
  expect(entry(location.href).pending).toEqual(start.pending);
  expect(referralHint()).toBeUndefined();
});
test("جدیدترین کد معتبر برای همان شغل، مستقل از شغل دیگر", async () => {
  api
    .mockResolvedValueOnce(detail())
    .mockResolvedValueOnce(detail(other))
    .mockResolvedValueOnce(detail());
  await openEntry(entry("/?ref=" + code));
  await openEntry(entry("/jobs/" + other + "?ref=" + code));
  await openEntry(entry("/jobs/" + job + "?ref=" + next));
  expect(referralHint()?.code).toBe(next);
  chooseJob(other);
  expect(activeJob()).toBe(other);
  expect(referralHint()?.code).toBe(code);
  forgetReferral(job);
  expect(referralHint()?.code).toBe(code);
  expect(referralHint(job)).toBeUndefined();
});
test("پارامتر تکراری، مخلوط و مسیر داخلی", () => {
  expect(entry("/?ref=" + code + "&ref=" + code).invalid).toBe(true);
  expect(entry("/?ref=" + code + "#ref=" + next).invalid).toBe(true);
  expect(entry("/jobs/new")).toBeUndefined();
  expect(entry("/jobs/suggestions")).toBeUndefined();
});
test("لغو قطعی و دستکاری سازمان از ارسال راهنما جلوگیری می‌کنند", async () => {
  api.mockResolvedValueOnce(detail());
  await openEntry(entry("/?ref=" + code));
  const key = "ats.referral.v3";
  sessionStorage.setItem(
    key,
    sessionStorage.getItem(key)!.replace(tenant, other),
  );
  api.mockRejectedValueOnce(new ApiError("invalid", 404));
  expect(await checkedHint(job)).toBeUndefined();
  expect(referralHint(job)).toBeUndefined();
  sessionStorage.setItem(key, "{");
  expect(referralHint()).toBeUndefined();
});
test("انقضا و خطای قابل بازیابی", async () => {
  api.mockResolvedValueOnce(detail());
  await openEntry(entry("/?ref=" + code));
  api.mockRejectedValueOnce(new ApiError("retry", 503));
  await expect(checkedHint()).rejects.toBeInstanceOf(ApiError);
  expect(referralHint()?.code).toBe(code);
  const clock = jest.spyOn(Date, "now").mockReturnValue(Date.now() + 70000);
  expect(referralHint()).toBeUndefined();
  clock.mockRestore();
});

test("پاسخ دیرهنگام نمی‌تواند پیوند جدیدتر را جایگزین کند", async () => {
  const old = entry("/?ref=" + code);
  const recent = entry("/?ref=" + next);
  api.mockResolvedValue(detail());
  await expect(openEntry(old)).rejects.toThrow();
  await openEntry(recent);
  expect(referralHint()?.code).toBe(next);
});
