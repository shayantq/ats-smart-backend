const { chromium } = require("playwright");
const lines = require("node:readline")
  .createInterface({ input: process.stdin })
  [Symbol.asyncIterator]();
const origin = process.env.REF_UI;
let stage = "start";
async function run() {
  const browser = await chromium.launch({
    channel: process.env.REF_BROWSER,
    executablePath: process.env.REF_BROWSER_PATH,
    headless: true,
  });
  const password = (await lines.next()).value;
  const press = (p, name) =>
    p.getByRole("button", { name, exact: true }).first().click();
  const wait = (p, text) =>
    p.getByText(text, { exact: true }).first().waitFor();
  async function login(email, width) {
    const p = await browser.newPage({ viewport: { width, height: 900 } });
    p.setDefaultTimeout(15000);
    await p.goto(origin);
    await p.fill("#login-email", email);
    await p.fill("#login-password", password);
    await press(p, "ورود");
    return p;
  }
  async function accept() {
    console.log("ticket");
    const token = (await lines.next()).value;
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.goto(origin + "/#ref-invite=" + token);
    await page.fill("input[name=password]", password);
    await page.check("input[name=create]");
    await page.check("input[name=consent]");
    await press(page, "تأیید دعوت");
    await wait(page, "دعوت تأیید شد. برای ادامه با حساب خود وارد شوید.");
    await page.close();
  }
  try {
    stage = "admin login";
    const admin = await login("admin@example.org", 1400);
    await admin.getByRole("link", { name: "معرفی کارکنان" }).click();
    stage = "policy";
    await press(admin, "سیاست پاداش");
    await admin.fill("[name=amount]", "1200000");
    await admin.fill("[name=days]", "0");
    await press(admin, "ثبت سیاست");
    await wait(admin, "نسخهٔ سیاست ثبت شد.");
    stage = "staff";
    await press(admin, "اعضا و دسترسی‌ها");
    await admin.fill("[name=email]", "employee@example.org");
    await press(admin, "دعوت همکار");
    await wait(admin, "دعوت برای ارسال ثبت شد.");
    await accept();
    stage = "employee login";
    const employee = await login("employee@example.org", 390);
    await press(employee, "ساخت لینک");
    const url = await employee.getByLabel("نشانی معرفی").inputValue();
    if (
      await employee.evaluate(
        () => document.documentElement.scrollWidth > innerWidth,
      )
    )
      throw Error("overflow");
    stage = "signup";
    const guest = await browser.newPage();
    await guest.goto(url);
    await guest.fill("[name=email]", "signup@example.org");
    await press(guest, "دریافت پیوند تأیید");
    await guest.getByRole("status").filter({ hasText: "۷۲" }).waitFor();
    await accept();
    stage = "direct";
    await press(employee, "معرفی مستقیم");
    await employee.selectOption("[name=job_id]", { index: 1 });
    await employee.fill("[name=email]", "direct@example.org");
    await employee.setInputFiles("[name=resume]", process.env.REF_CV);
    await employee.check("[name=permission]");
    await press(employee, "ارسال معرفی");
    await wait(employee, "معرفی در انتظار تأیید کارجو است.");
    await accept();
    stage = "history";
    await press(employee, "پیگیری معرفی");
    await press(employee, "تازه‌سازی");
    await wait(employee, "تأیید معرفی");
    stage = "hr download";
    await press(admin, "معرفی‌های سازمان");
    await press(admin, "تازه‌سازی");
    const [file] = await Promise.all([
      admin.waitForEvent("download"),
      press(admin, "دریافت رزومه"),
    ]);
    if (await file.failure()) throw Error("download");
    const fs = require("node:fs");
    if (
      !fs
        .readFileSync(await file.path())
        .equals(fs.readFileSync(process.env.REF_CV))
    )
      throw Error("resume mismatch");
    await wait(admin, "رزومه برای دانلود آماده شد.");
    for (const kind of ["signup", "direct"]) {
      stage = "apply " + kind;
      const person = await login(kind + "@example.org", 390);
      await person.getByLabel(/آگهی شغلی مقصد/).selectOption({ index: 1 });
      await person.setInputFiles(
        'input[aria-label="فایل رزومه"]',
        process.env.REF_CV,
      );
      await press(person, "ارسال رزومه");
      await person.getByText("معرفی معتبر ثبت شد.").first().waitFor();
      await person.close();
    }
    stage = "decisions";
    await press(admin, "بررسی انتساب‌ها");
    await press(admin, "تازه‌سازی");
    await admin.getByText("معرفی معتبر", { exact: true }).nth(1).waitFor();
    stage = "transition";
    await admin.evaluate(async () => {
      const { apiRequest } = await import("/src/services/apiClient.ts");
      const { items } = await apiRequest("/referrals/decisions/");
      await apiRequest("/applications/" + items[0].application_id + "/status", {
        method: "PUT",
        body: JSON.stringify({
          current_status: "Draft",
          new_status: "Applied",
        }),
      });
    });
    stage = "employee notice";
    await press(employee, "پیگیری معرفی");
    for (let i = 0; i < 20; i++) {
      await press(employee, "تازه‌سازی");
      if (await employee.getByText(/به مرحلهٔ «ثبت درخواست» رسید/).isVisible())
        break;
      await employee.waitForTimeout(500);
    }
    await press(employee, "علامت‌گذاری به‌عنوان خوانده‌شده");
    await wait(employee, "اعلان خوانده شد.");
    stage = "hr progress";
    await press(admin, "تازه‌سازی");
    await wait(admin, "وضعیت فعلی · ثبت درخواست");
    await admin.getByText("تاریخچهٔ مراحل و ایمیل‌ها").click();
    await admin.getByText(/ایمیل پذیرفته‌شده توسط سرویس ایمیل/).waitFor();
    stage = "hire";
    console.log("hire");
    await admin.evaluate(async () => {
      const { apiRequest } = await import("/src/services/apiClient.ts");
      const { items } = await apiRequest("/referrals/decisions/");
      let current_status = "Applied";
      for (const new_status of [
        "Screening",
        "Technical Interview",
        "HR Interview",
        "Offer",
        "Accepted",
        "Hired",
      ]) {
        await apiRequest(
          "/applications/" + items[0].application_id + "/status",
          {
            method: "PUT",
            body: JSON.stringify({ current_status, new_status }),
          },
        );
        current_status = new_status;
      }
    });
    async function record(page, title, ref) {
      stage = title;
      const panel = page
        .locator("details")
        .filter({ has: page.locator("summary", { hasText: title }) })
        .last();
      await panel.locator("summary").click();
      if (ref) await panel.locator("[name=reference]").fill(ref);
      await panel.locator("input[type=checkbox]").check();
      await panel.getByRole("button", { name: "ثبت نهایی" }).click();
    }
    await press(admin, "پاداش‌ها");
    await record(admin, "تأیید تداوم اشتغال و پایان دوره");
    await record(admin, "تأیید پاداش");
    await wait(admin, "عملیات ثبت شد.");
    stage = "finance";
    const finance = await login("finance@example.org", 390);
    await record(finance, "ثبت پرداخت", "TEST-REF-4231");
    await wait(finance, "عملیات ثبت شد.");
    stage = "employee paid";
    await press(employee, "پاداش‌ها");
    await employee
      .locator("article h3")
      .filter({ hasText: "پرداخت ثبت شده" })
      .first()
      .waitFor();
    if (await employee.getByText("TEST-REF-4231").count())
      throw Error("reference visible");
    stage = "ranking";
    await press(employee, "رتبه‌بندی معرفی");
    await wait(employee, "شما");
    stage = "analytics";
    await admin.evaluate(async () => {
      const { apiRequest } = await import("/src/services/apiClient.ts");
      const report = await apiRequest("/analytics/sources");
      const row = report.items.find((x) => x.source === "referral");
      const board = await apiRequest("/referrals/leaderboard/");
      const ledger = await apiRequest("/referrals/rewards/?state=paid");
      if (
        row?.verified_referrals !== 2 ||
        row.submitted_hires !== 1 ||
        board[0].volume !== 2 ||
        board[0].hired !== 1 ||
        ledger.totals.length !== 1 ||
        ledger.totals[0].total !== "1200000"
      )
        throw Error("aggregate mismatch");
    });
    stage = "theme";
    async function changeTheme(p, theme) {
      const account = p.locator('summary[aria-label^="حساب کاربری"]');
      await account.click();
      await p.getByLabel("حالت نمایش").selectOption(theme);
      await p.keyboard.press("Escape");
      await p.getByLabel("حالت نمایش").waitFor({ state: "hidden" });
    }
    for (const p of [finance, employee]) {
      await changeTheme(p, "dark");
      await p.waitForFunction(() =>
        document.documentElement.classList.contains("dark"),
      );
      if (
        await p.evaluate(
          () =>
            document.documentElement.scrollWidth > innerWidth ||
            !document.querySelector('[dir="rtl"]'),
        )
      )
        throw Error("mobile layout");
    }
    await employee
      .getByRole("region", { name: "جدول رتبه‌بندی معرفی" })
      .focus();
    await changeTheme(employee, "light");
    stage = "revoke";
    await press(employee, "لینک‌های من");
    employee.once("dialog", (dialog) => dialog.accept());
    await press(employee, "لغو لینک");
    await wait(employee, "لینک لغو شد.");
    await guest.reload();
    await guest.getByRole("alert").waitFor();
    console.log("browser passed");
  } finally {
    for (const context of browser.contexts()) await context.close();
    await browser.close();
  }
}
run()
  .then(() => process.exit(0))
  .catch((e) => {
    console.error(
      "failed",
      stage,
      e.name,
      String(e.message).split("\n")[0].split("http")[0],
    );
    process.exit(1);
  });
