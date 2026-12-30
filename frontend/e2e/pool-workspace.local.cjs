const { chromium } = require("playwright"),
  fs = require("fs"),
  base = "http://127.0.0.1:17653";

(async () => {
  const browser = await chromium.launch({
    channel: "chrome",
    args: ["--enable-precise-memory-info"],
  });
  const pw = fs.readFileSync(0, "utf8").trim();
  try {
    for (const role of ["admin"]) {
      let p = await browser.newPage({
        viewport: { width: 1440, height: 900 },
        colorScheme: "light",
      });
      p.setDefaultTimeout(10000);
      await p.route("**/*", (r) =>
        [base, "http://127.0.0.1:17654"].includes(
          new URL(r.request().url()).origin,
        )
          ? r.continue()
          : r.abort(),
      );
      try {
        p.on("response", (r) => {
          if (r.status() >= 400)
            console.log(
              r.status(),
              new URL(r.url()).pathname.replace(/[a-f0-9-]{25,}/g, "id"),
            );
        });
        p.on("pageerror", (e) => console.log(e.message.slice(0, 100)));
        await p.goto(base);
        await p.fill("#login-email", role + "@example.org");
        await p.fill("#login-password", pw);
        await p.getByRole("button", { name: "ورود", exact: true }).click();
        await p.locator("#main-content").waitFor();
        const assert = require("node:assert/strict");
        const click = (name) =>
            p.getByRole("button", { name, exact: true }).click(),
          nav = (path) =>
            p
              .locator('a[href^="' + path + '"]')
              .first()
              .click(),
          row = (i) => p.locator('tr[data-index="' + i + '"] input');
        let ids = [],
          calls = 0;
        p.on("response", async (r) => {
          if (r.url().includes("/directory/") && r.ok()) {
            calls++;
            const res = await r.json();
            ids.push(...res.items.map((x) => x.id));
          }
        });
        await click("جمع کردن نوار کناری");
        await click("باز کردن نوار کناری");
        await nav("/talent/pools");
        await p.locator(".pool-list a").filter({ hasText: "مهندسان" }).click();
        await row(0).check();
        await row(0).press("ArrowDown");
        await p.waitForTimeout(120);
        assert.equal(
          await p.evaluate(
            () => document.activeElement.closest("tr")?.dataset.index,
          ),
          "1",
        );
        const measure = () =>
          p.evaluate(async () => {
            const e = document.querySelector(".member-scroll"),
              ms = [],
              mem = () => performance.memory.usedJSHeapSize,
              initial = mem();
            let prev = 0,
              maxRows = 0,
              maxNodes = 0;
            for (let i = 0; i < 241; i++) {
              const t = await new Promise(requestAnimationFrame);
              if (i) ms.push(t - prev);
              prev = t;
              e.scrollTop += 46;
              if (i % 10 === 0) {
                maxRows = Math.max(
                  maxRows,
                  e.querySelectorAll("tr[data-index]").length,
                );
                maxNodes = Math.max(
                  maxNodes,
                  document.querySelectorAll("*").length,
                );
              }
            }
            return {
              fps: 240000 / ms.reduce((a, b) => a + b),
              p95: ms.sort((a, b) => a - b)[227],
              missed: ms.reduce(
                (a, b) => a + Math.max(0, Math.round(b / 16.667) - 1),
                0,
              ),
              maxRows,
              maxNodes,
              initial,
              end: mem(),
              scroll: e.scrollTop,
            };
          });
        const stats = await measure();
        console.log(JSON.stringify({ ...stats, calls, loaded: ids.length }));
        const scroll = (y) =>
          p
            .locator(".member-scroll")
            .evaluate((e, y) => (e.scrollTop = y ? e.scrollHeight : 0), y);
        while (ids.length < 5000) {
          const loaded = ids.length;
          const until = Date.now() + 15000;
          do {
            await scroll(true);
            await p.waitForTimeout(100);
          } while (ids.length === loaded && Date.now() < until);
          assert(ids.length > loaded, "توقف پیمایش در ردیف " + loaded);
        }
        console.log(
          "full",
          ids.length,
          new Set(ids).size,
          calls,
          await p.locator("tr[data-index]").count(),
        );
        assert.equal(new Set(ids).size, 5000);
        assert.equal(ids.length, 5000);
        await scroll(true);
        const last = p.locator('tr[data-index="4999"] .crm-trigger'),
          d = p.locator(".crm-drawer");
        await last.focus();
        const position = () =>
          p.locator(".member-scroll").evaluate((e) => e.scrollTop);
        const y = await position(),
          before = calls;
        await p.keyboard.press("Enter");
        await d.locator(".crm-identity").waitFor();
        await d.getByText("سوابق", { exact: true }).click();
        await p.keyboard.press("Escape");
        await d.waitFor({ state: "detached" });
        assert.equal(await position(), y);
        assert.equal(calls, before);
        assert(await last.evaluate((e) => document.activeElement === e));
        await scroll(false);
        await row(0).waitFor();
        console.log("after drawer", JSON.stringify(await measure()));

        await scroll(false);
        await row(0).waitFor();
        assert(await row(0).isChecked());
        await p.getByLabel("جست‌وجوی نام").fill("نیلوفر");
        await p
          .locator('tr[data-index="0"]')
          .filter({ hasText: "نیلوفر" })
          .waitFor();
        assert.equal(await p.locator(".selection-bar").count(), 0);
        await click("فیلترها");
        await p.getByLabel("منبع عضویت").selectOption("manual");
        await p
          .getByRole("combobox", { name: /برچسب/ })
          .selectOption({ label: "پایتون" });
        await p.getByLabel("مرتب‌سازی").selectOption("highest");
        await p
          .locator('tr[data-index="0"]')
          .filter({ hasText: "پایتون" })
          .waitFor();
        await p.getByLabel("حداقل امتیاز").fill("90");
        await p.getByLabel("حداکثر امتیاز").fill("95");
        await p
          .locator('tr[data-index="0"]')
          .filter({ hasText: /۹[۰-۵]٪/ })
          .waitFor();
        const first = await p.locator('tr[data-index="0"]').innerText();
        assert(
          first.includes("نیلوفر") &&
            first.includes("دستی") &&
            first.includes("پایتون"),
        );
        const trigger = p.locator(".crm-trigger").first(),
          button = (name) =>
            d.getByRole("button", { name, exact: true }).click();
        await trigger.click();
        await d.locator(".crm-identity").waitFor();
        assert.equal(await p.getByLabel("جست‌وجوی نام").inputValue(), "نیلوفر");
        const tagName = "بررسی " + Date.now(),
          removeTag = d.getByLabel("جدا کردن " + tagName);
        await button("افزودن برچسب");
        await d.getByLabel("نام برچسب").fill(tagName);
        await d.getByRole("button", { name: /ساخت و افزودن/ }).click();
        await removeTag.click();
        await removeTag.waitFor({ state: "hidden" });
        await button("افزودن برچسب");
        await button(tagName);
        await removeTag.click();
        await removeTag.waitFor({ state: "hidden" });
        console.log("tags ok");
        await button("یادداشت‌ها");
        const note = d.locator("textarea"),
          entry = d.locator("article").filter({ hasText: tagName });
        await note.fill(tagName);
        await button("ثبت یادداشت");
        await entry.getByText("ویرایش").click();
        await d.getByRole("checkbox").uncheck();
        await note.fill(tagName + " برای بررسی ");
        await note.press("@");
        await d.getByRole("option").first().waitFor();
        await p.keyboard.press("Enter");
        await d.locator('[aria-label^="حذف اشاره"]').first().waitFor();
        await button("ذخیره تغییرات");
        await entry.getByText(/برای بررسی/).waitFor();
        await entry.getByText("حذف").click();
        await p.getByText("تأیید حذف").click();
        await entry.waitFor({ state: "detached" });
        console.log("notes ok");
        await note.fill("پیش‌نویس");
        await p.goBack();
        await p.getByText("ادامه ویرایش").click();
        assert.equal(await note.inputValue(), "پیش‌نویس");
        await p.keyboard.press("Escape");
        await p.getByText("بستن بدون ذخیره").click();
        await d.waitFor({ state: "detached" });
        assert(await trigger.evaluate((e) => document.activeElement === e));
        console.log("back and focus ok");
        await nav("/campaigns");
        await click("کمپین جدید");
        await p.getByLabel("نام کمپین").fill("پیش‌نویس آزمایشی");
        await nav("/reports");
        await nav("/campaigns");
        assert.equal(
          await p.getByLabel("نام کمپین").inputValue(),
          "پیش‌نویس آزمایشی",
        );
        console.log("draft ok");
        await nav("/talent/pools");
        const destination = "مقصد آزمایش " + Date.now();
        await click("استخر جدید");
        await p.getByLabel("نام استخر").fill(destination);
        await click("ساخت استخر");
        await p.locator("h1").filter({ hasText: destination }).waitFor();
        await click("استخر جدید");
        await p.getByLabel("نام استخر").fill("آزمون " + Date.now());
        await click("ساخت استخر");
        await click("افزودن عضو");
        await row(0).check();
        await row(1).check();
        await click("افزودن انتخاب‌شده‌ها");
        await click("تأیید نهایی");
        await p.locator("dialog").waitFor({ state: "hidden" });
        await row(1).waitFor();
        await click("ویرایش");
        await p.getByLabel("نام استخر").fill("ویرایش " + Date.now());
        await click("ذخیره تغییرات");
        await p.locator("h1").filter({ hasText: "ویرایش" }).waitFor();
        await row(0).check();
        await click("انتقال");
        await p.getByLabel("استخر مقصد").selectOption({ label: destination });
        await click("تأیید نهایی");
        await row(1).waitFor({ state: "detached" });
        await row(0).check();
        await click("حذف عضویت");
        await click("تأیید نهایی");
        await p.getByText("هنوز عضوی در این استخر نیست.").waitFor();
        console.log("bulk ok");
      } catch (e) {
        console.log(e.message.slice(0, 320));
        process.exitCode = 1;
      } finally {
        await p.close();
      }
    }
  } finally {
    await browser.close();
  }
})();
