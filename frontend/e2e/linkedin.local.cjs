// Isolated local stack only. Seed a disposable tenant first and pass a synthetic PDF as base64 on stdin.
const { chromium, expect } = require("@playwright/test");
const { readFileSync } = require("node:fs");
const pdf = Buffer.from(readFileSync(0, "utf8").trim(), "base64");
const run = Date.now().toString();
async function main() {
  const browser = await chromium.launch({ channel: process.env.E2E_BROWSER_CHANNEL || "msedge" });
  const page = await browser.newPage({ viewport: { width: 1400, height: 980 } });
  const errors = [];
  page.setDefaultTimeout(12000);
  page.on("pageerror", e => errors.push(e.name));
  page.on("response", r => {
    if (r.status() >= 400 && r.status() !== 409) console.log(r.status(), new URL(r.url()).pathname);
  });
  const button = name => page.getByRole("button", { name, exact: true });
  const tab = name => page.getByRole("link", { name, exact: true }).click();
  try {
    await page.goto("http://localhost:5173/");
    await page.locator("#login-email").fill(process.env.E2E_HR_EMAIL);
    await page.locator("#login-password").fill(process.env.E2E_PASSWORD);
    await button("ورود").click();
    await tab("جذب استعداد");
    await page.getByLabel("نام استخر جدید").fill("آزمون " + run);
    await button("ساخت استخر").click();
    await expect(page.getByLabel("استخر مقصد").locator("option:checked")).toHaveText("آزمون " + run);
    await page.locator("input[type=file]").setInputFiles({ name: "test.pdf", mimeType: "application/pdf", buffer: pdf });
    await button("ثبت پروفایل").click();
    await expect(button("بررسی دوباره موارد مشابه")).toBeVisible({ timeout: 75000 });
    console.log("PDF + RQ OK");
    await page.getByLabel("روش ورود").selectOption("json");
    await page.locator("textarea").fill(JSON.stringify({ email: "jane@example.org", skills: ["Java"] }));
    await button("ثبت پروفایل").click();
    const comparison=page.getByRole("dialog",{name:"مقایسه و ادغام پروفایل‌ها"});
    await expect(comparison).toBeVisible();
    await expect(comparison.getByRole("radio").first()).toBeChecked();
    await page.keyboard.press("Escape");
    await expect(button("مقایسه و ادغام")).toBeFocused();
    await button("مقایسه و ادغام").click();
    await page.getByLabel("مهارت‌ها", {exact:true}).selectOption("union");
    await expect(button("تأیید و ادغام")).toBeDisabled();
    await button("دیدن نتیجه").click();
    await expect(comparison.getByRole("region",{name:"پیش‌نمایش نتیجه"})).toBeFocused();
    await expect(comparison.getByText(/ترکیب بدون تکرار/)).toBeVisible();
    await comparison.getByRole("checkbox").check();
    await button("تأیید و ادغام").click();
    await expect(page.getByRole("status").filter({hasText:"ادغام شد"})).toBeVisible();
    console.log("JSON + merge OK");
    await tab("داشبورد تحلیلی");
    await page.getByRole("combobox", {name:"استخر استعداد"}).selectOption({label:"آزمون " + run});
    await page.getByRole("combobox", {name:"منبع جذب"}).selectOption("linkedin");
    const card = page.getByRole("button", {name:/ورود موفق/});
    await expect(card).toContainText("۲");
    await card.click();
    await expect(page.locator("#source-details time")).toHaveCount(2);
    console.log("pool + analytics + details OK");
    await page.setViewportSize({width:390,height:844});
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    for (const name of ["داشبورد تحلیلی","جذب استعداد"]) {
      if (!await page.getByRole("link",{name,exact:true}).isVisible()) await button("باز کردن منو").click();
      await tab(name);
      await page.waitForLoadState("networkidle");
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    }
    expect(errors).toEqual([]);
    console.log("mobile dark + JS OK");
  } catch (e) {
    console.log("alerts", await page.getByRole("alert").allTextContents(), "errors", errors);
    throw e;
  } finally { await browser.close(); }
}
main().catch(e => { console.error(e.message.slice(0, 900)); process.exitCode = 1; });
