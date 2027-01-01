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
  async function accept(existing=false) {
    console.log("ticket");
    const token = (await lines.next()).value;
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.goto(origin + "/#ref-invite=" + token);
    await page.fill("input[name=password]", password);
    if(!existing)await page.check("input[name=create]");
    await page.check("input[name=consent]");
    await press(page, "تأیید دعوت");
    await wait(page, "دعوت تأیید شد. برای ادامه با حساب خود وارد شوید.");
    await page.close();
  }
    async function changeTheme(p, theme) {
      const account = p.locator('summary[aria-label^="حساب کاربری"]');
      await account.click();
      await p.getByLabel("حالت نمایش").selectOption(theme);
      await p.keyboard.press("Escape");
      await p.getByLabel("حالت نمایش").waitFor({ state: "hidden" });
    }
  async function evidence(page,name,all=false){
    if(!process.env.FINAL_SHOTS)return;
    const dir=process.env.FINAL_SHOTS;
    require("node:fs").mkdirSync(dir,{recursive:true});
    const old=page.viewportSize();
    for(const theme of all?["light","dark"]:["current"]){
      if(all)await changeTheme(page,theme);
      for(const width of all?[390,768,1366,1440]:[old.width]){
        await page.setViewportSize({width,height:width===390?844:960});
        await page.evaluate(async()=>{await document.fonts.ready;window.scrollTo(0,0)});
        await page.waitForTimeout(250);
        if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error("overflow "+name+width);
        await page.screenshot({path:dir+"/"+name+"-"+theme+"-"+width+".png",fullPage:true,animations:"disabled"});
      }
    }
    await page.setViewportSize(old);
    if(all)await changeTheme(page,"light");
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
    await employee.getByText("ساخت لینک",{exact:true}).first().waitFor();
    await evidence(employee,"jobs",true);
    await employee.context().grantPermissions(["clipboard-read","clipboard-write"],{origin});
    await press(employee, "ساخت لینک");
    const url = await employee.getByLabel("نشانی معرفی").inputValue();
    if (!/^\?ref=[\w-]{22}$/.test(new URL(url).search)) throw Error("canonical link");
    const shares = await employee.locator(".opp-share a").evaluateAll(links => links.map(a => a.href));
    if (shares.length !== 3 || !shares.every(href => decodeURIComponent(href).includes(url))) throw Error("share destinations");
    if (
      await employee.evaluate(
        () => document.documentElement.scrollWidth > innerWidth,
      )
    )
      throw Error("overflow");
    await evidence(employee,"share");
    if(await employee.evaluate(()=>navigator.clipboard.readText())!==url)throw Error("clipboard");
    await employee.keyboard.press("Escape");
    await employee.locator(".opp-share").waitFor({state:"detached"});
    await employee.evaluate(()=>Object.defineProperty(navigator,"clipboard",{configurable:true,value:undefined}));
    await press(employee, "کپی لینک");
    await wait(employee,"برای کپی دستی، نشانی را انتخاب کنید.");
    if(await employee.getByLabel("نشانی معرفی").inputValue()!==url)throw Error("manual copy");
    await employee.keyboard.press("Escape");
    await employee.evaluate(()=>Reflect.deleteProperty(navigator,"clipboard"));
    stage = "signup";
    const guest = await browser.newPage();

    const link=new URL(url),code=link.searchParams.get("ref");
    if(!/^\/jobs\/[a-f0-9-]{36}$/.test(link.pathname))throw Error("job path");
    stage="lost visit response";
    await guest.route("**/referrals/visit/",async route=>{await route.fetch();await route.abort()},{times:1});
    await guest.goto(url+"&campaign=test");
    await press(guest,"تلاش دوباره");
    await guest.locator(".opening-welcome").waitFor();
    if(guest.url().includes(code)||!guest.url().includes("campaign=test"))throw Error("clean URL");
    await guest.reload();
    await guest.locator(".opening-welcome").waitFor();
    stage="duplicate tab";
    const [copy]=await Promise.all([guest.waitForEvent("popup",{timeout:8000}),guest.evaluate(()=>{window.open(location.href)})]);
    if(copy){await copy.locator(".opening-welcome").waitFor();await copy.close()}
    stage="legacy";
    await guest.goto(origin+"/#ref="+code);
    await guest.locator(".opening-welcome").waitFor();
    if(process.env.R3_SHOTS){
      const dir=process.env.R3_SHOTS;
      require("node:fs").mkdirSync(dir,{recursive:true});
      if(process.env.REF_AXE)await guest.addScriptTag({path:process.env.REF_AXE});
      for(const theme of ["light","dark"]){
        await guest.getByLabel("حالت نمایش").selectOption(theme);
        for(const width of [390,768,1366,1440]){
          await guest.setViewportSize({width,height:width===390?844:960});
          await guest.evaluate(async()=>{await document.fonts.ready;document.activeElement.blur()});
          await guest.waitForTimeout(220);
          if(await guest.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error("overflow "+width);
          await guest.screenshot({path:dir+"/"+theme+"-"+width+".png",fullPage:true,animations:"disabled"});
          if(process.env.REF_AXE)console.log("public axe",theme,width,JSON.stringify(await guest.evaluate(async()=> (await window.axe.run(".opening")).violations.map(v=>[v.id,v.nodes[0].target,v.nodes[0].failureSummary]))));
        }
      }
    }
    const noStorage=await browser.newPage();
    await noStorage.addInitScript(()=>Object.defineProperty(window,"sessionStorage",{get(){throw new DOMException("blocked","SecurityError")}}));
    await noStorage.goto(url);
    await noStorage.locator(".opening-welcome").waitFor();
    await press(noStorage,"ورود به حساب کارجویی");
    await noStorage.locator("#login-email").waitFor();await noStorage.close();
    stage="registration";

    await guest.fill("[name=email]", "signup@example.org");
    await press(guest, "دریافت پیوند تأیید");
    await guest.getByRole("status").filter({ hasText: "۷۲" }).waitFor();
    await press(guest,"ساخت حساب کارجویی");
    await guest.fill("#register-email","signup@example.org");
    await guest.fill("#register-password",password);
    await guest.locator('input[type=checkbox]').check();
    await press(guest,"ثبت‌نام");
    await guest.locator("#login-email").waitFor();
    await accept(true);
    stage = "direct";
    await press(employee.locator(".ref-nav"), "معرفی مستقیم");
    await employee.selectOption("[name=job_id]", { index: 1 });
    await employee.fill("[name=email]", "direct@example.org");
    await employee.fill("[name=candidate_name]", "کاربر آزمایشی");
    await employee.fill("[name=note]", "همکار سابق در پروژه");
    await employee.setInputFiles("[name=resume]", process.env.REF_CV);
    await employee.check("[name=permission]");
    await evidence(employee,"direct");
    await press(employee, "ارسال معرفی");
    await wait(employee, "معرفی در انتظار تأیید کارجو است.");
    await accept();
    stage = "history";
    await press(employee, "پیگیری معرفی");
    await press(employee, "تازه‌سازی");
    await employee.locator(".pr-row .pr-stage").filter({hasText:"تأیید معرفی"}).waitFor();
    stage = "hr download";
    await press(admin, "معرفی‌های سازمان");
    await press(admin, "تازه‌سازی");
    await admin.locator(".ra-record").filter({hasText:"همکار سابق در پروژه"}).locator("summary").first().click();
    await wait(admin, "همکار سابق در پروژه");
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
      const person = kind==="signup"?guest:await browser.newPage();
      if(kind==="direct"){
        await person.goto(url);
        await person.locator(".opening-welcome").waitFor();
        await press(person,"ورود به حساب کارجویی");
      }
      person.on("response",r=>{const p=new URL(r.url()).pathname;if(p.startsWith("/api/v1/")&&/login|resumes|context|auth\/me/.test(p))console.log("response",p,r.status())});
      await person.reload();
      await person.fill("#login-email",kind+"@example.org");
      await person.fill("#login-password",password);
      await press(person,"ورود");
      stage="upload widget "+kind;
      await person.getByLabel("کد معرفی اختیاری").waitFor();
      if(await person.getByLabel("کد معرفی اختیاری").inputValue()!==code)throw Error("missing context");
      if(kind==="signup")await person.evaluate(()=>{
        const send=window.fetch.bind(window);
        window.fetch=async (...args)=>{
          const response=await send(...args);
          if(new URL(response.url).pathname.endsWith("/resumes/upload")&&response.status===202){
            window.fetch=send;
            throw new TypeError("simulated lost response");
          }
          return response;
        };
      });
      await person.getByLabel(/آگهی شغلی مقصد/).selectOption({ index: 1 });
      await person.setInputFiles(
        'input[aria-label="فایل رزومه"]',
        process.env.REF_CV,
      );
      stage="receipt "+kind;
      await press(person, "ارسال رزومه");
      await person.getByText(kind==="signup"?/ثبت درخواست تأیید شد.*معرفی معتبر ثبت شد/:/معرفی معتبر ثبت شد/).first().waitFor();
      if(await person.evaluate(()=>sessionStorage.getItem("ats.referral.v3")))throw Error("context left after completion");
      if(person!==guest)await person.close();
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
    console.log("employee notice");
    await press(employee, "پیگیری معرفی");
    const notice = employee.getByRole("button",{name:/اعلان خوانده‌نشده/}).first();
    const deadline = Date.now() + 35000;
    while (!(await notice.isVisible()) && Date.now() < deadline) {
      await press(employee, "تازه‌سازی");
      await notice.waitFor({ timeout: 1500 }).catch((error) => {
        if (error.name !== "TimeoutError") throw error;
      });
    }
    if (!(await notice.isVisible())) throw Error("missing applied notice");
    stage = "read notice";
    await notice.focus();
    await employee.keyboard.press("Enter");
    await employee.locator(".pr-notice").filter({hasText:"ثبت درخواست"}).waitFor();
    await press(employee, "خواندم");
    await wait(employee, "اعلان خوانده شد.");
    stage = "hr progress";
    await press(admin, "تازه‌سازی");
    await wait(admin, "وضعیت فعلی · ثبت درخواست");
    await admin.getByText("تاریخچهٔ مراحل و ایمیل‌ها").click();
    stage = "milestone email";
    console.log("milestone email");
    const emailStatus = admin.getByText(/ایمیل پذیرفته‌شده توسط سرویس ایمیل/);
    await emailStatus.waitFor({ timeout: 40000 });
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
      console.log("reward action", title);
      const panel = page
        .locator("details")
        .filter({ has: page.locator("summary", { hasText: title }) })
        .last();
      await panel.locator("summary").click({ timeout: 60000 });
      if(title==="تأیید تطبیق")await panel.locator("[name=reason]").fill("تطبیق با رسید آزمایشی");
      if (ref) await panel.locator("[name=reference]").fill(ref);
      await panel.locator("input[type=checkbox]").check();
      await panel.getByRole("button", { name: "ثبت نهایی" }).click();
      if(ref)await evidence(page,"confirm");
      await press(page,ref?"ثبت پرداخت انجام‌شده":"تأیید و ثبت");
    }
    await press(admin, "پاداش‌ها");
    await record(admin, "تأیید تداوم اشتغال و پایان دوره");
    await record(admin, "تأیید پاداش");
    await wait(admin, "عملیات ثبت شد.");
    stage = "finance";
    const finance = await login("finance@example.org", 390);
    await record(finance, "ثبت پرداخت", "TEST-REF-4231");
    await wait(finance, "عملیات ثبت شد.");
    await record(finance,"تأیید تطبیق");
    await finance.locator(".ra-note").filter({hasText:"تأیید تطبیق"}).first().waitFor();
    stage = "policy revision";
    await press(admin,"سیاست پاداش");
    await press(admin,"ویرایش");
    await admin.fill("[name=amount]","2345.6789");
    await admin.fill("[name=currency]","USD");
    await press(admin,"ثبت نسخهٔ جدید");
    await wait(admin,"نسخهٔ سیاست ثبت شد.");
    await admin.locator("summary").filter({hasText:"سوابق سیاست"}).first().click();
    await admin.getByText(/نسخهٔ قبل/).first().waitFor();
    if(process.env.REF_ADMIN_SHOTS){
      const dir=process.env.REF_ADMIN_SHOTS;
      require("node:fs").mkdirSync(dir,{recursive:true});
      async function capture(p,name){
        for(const theme of ["light","dark"]){
          await changeTheme(p,theme);
          for(const width of [390,768,1366,1440]){
            await p.setViewportSize({width,height:width===390?844:960});
            await p.evaluate(async()=>{await document.fonts.ready;document.activeElement.blur();window.scrollTo(0,0)});
            await p.waitForTimeout(240);
            if(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error(name+" overflow "+width);
            await p.screenshot({path:dir+"/"+name+"-"+theme+"-"+width+".png",fullPage:true,animations:"disabled"});
            if(process.env.REF_ADMIN_AXE){
              if(!await p.evaluate(()=>!!window.axe))await p.addScriptTag({path:process.env.REF_ADMIN_AXE});
              const issues=await p.evaluate(async()=> (await window.axe.run(".ref-workspace")).violations.map(v=>[v.id,v.nodes[0].target,v.nodes[0].failureSummary]));
              console.log("axe",name,theme,width,JSON.stringify(issues));if(issues.length)throw Error("accessibility "+name);
            }
          }
        }
      }
      await capture(admin,"policy");
      await press(admin,"معرفی‌های سازمان");
      await admin.selectOption(".ra-filters [name=reward]","paid");
      await press(admin,"اعمال فیلتر");
      await admin.locator(".ra-record summary").filter({hasText:"پرداخت شده"}).first().click();
      await admin.locator(".ra-detail").getByText("مسیر پاداش").waitFor();
      await capture(admin,"management");
      await press(admin,"رتبه‌بندی معرفی");
      await admin.locator(".ra-board meter").first().waitFor();
      const start = admin.locator(".ra-filters [name=start]");
      await start.fill("2025-03-21");
      await admin.locator(".ra-filters small").filter({hasText:"فروردین"}).waitFor();
      await Promise.all([admin.waitForResponse(r=>r.url().includes("leaderboard/?start=2025-03-21")&&r.ok()),press(admin,"نمایش رتبه‌ها")]);
      await admin.locator(".ra-board meter").first().waitFor();
      await capture(admin,"board");
      await press(admin,"همهٔ دوره‌ها");
      if(await start.inputValue() || await admin.getByText(/فروردین/).count())throw Error("date reset");
      await finance.locator("summary").filter({hasText:"سوابق و تطبیق"}).first().click();
      await capture(finance,"finance");
    }
    stage = "employee paid";
    await press(employee, "پاداش‌ها");
    await employee.locator(".pr-row").filter({ hasText: "پرداخت ثبت شده" }).first().waitFor();
    await employee.locator(".pr-row button").first().click();
    await employee.getByText(/ثبت پرداخت ·/).waitFor();
    await employee.getByText("پایان دوره و تداوم اشتغال تأیید شد").waitFor();
    await press(employee, "پیگیری معرفی");
    await employee.locator(".pr-row").nth(1).waitFor();
    await employee.locator(".pr-stats dd").last().waitFor();
    const stats = await employee.locator(".pr-stats dd").allTextContents();
    if (stats[0]!=="۱" || stats[2]!=="۲" || stats[3]!=="۲" || stats[4]!=="۱" ||
        await employee.locator(".pr-row").count()!==2) throw Error("personal totals "+stats);
    if(await employee.locator("#personal-filters").isHidden())await press(employee,"جست‌وجو و فیلتر");
    const search=employee.locator(".pr-filters input");
    await search.fill("missing-job");
    await employee.locator(".pr-empty").waitFor();
    await evidence(employee,"empty");
    await search.clear();
    await employee.locator(".pr-row").nth(1).waitFor();
    const delayed="**/personal/history/**q=slow*";
    await employee.route(delayed,async route=>{
      await new Promise(resolve=>setTimeout(resolve,1250));
      await route.continue().catch(()=>{});
    });
    const slow=employee.waitForRequest(req=>req.url().includes("q=slow"));
    await search.fill("slow");
    await slow;
    await wait(employee,"دریافت سوابق…");
    await evidence(employee,"loading");
    await search.clear();
    await employee.locator(".pr-row").nth(1).waitFor();
    await employee.waitForTimeout(1400);
    if(await employee.locator(".pr-row").count()!==2)throw Error("stale response");
    await employee.unroute(delayed);
    await employee.route("**/personal/summary/",route=>route.fulfill({status:503,json:{detail:"unavailable"}}),{times:1});
    await press(employee,"تازه‌سازی");
    await employee.locator(".pr-ledger [role=alert]").waitFor();
    await evidence(employee,"error");
    await press(employee,"تازه‌سازی");
    await employee.locator(".pr-ledger [role=alert]").waitFor({state:"detached"});
    await employee.selectOption(".pr-filters [name=reward]","paid");
    await employee.locator(".pr-row").nth(1).waitFor({state:"detached"});
    await employee.locator(".pr-row button").click();
    await employee.getByText(/ثبت پرداخت ·/).waitFor();
    if(process.env.REF_SHOTS) {
      const dir=process.env.REF_SHOTS;
      require("node:fs").mkdirSync(dir,{recursive:true});
      for(const theme of ["light","dark"]){
        await changeTheme(employee,theme);
        for(const width of [390,768,1366,1440]){
          await employee.setViewportSize({width,height:width===390?844:960});
          await employee.evaluate(async()=>{await document.fonts.ready;document.activeElement.blur();window.scrollTo(0,0)});
          await employee.waitForTimeout(300);
          if(await employee.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw Error("ledger overflow "+width);
          await employee.screenshot({path:dir+"/"+theme+"-"+width+"-detail.png",fullPage:true,animations:"disabled"});
          if(process.env.REF_AXE) {
            if(!await employee.evaluate(()=>!!window.axe))await employee.addScriptTag({path:process.env.REF_AXE});
            const issues=await employee.evaluate(async()=> (await window.axe.run(".pr-ledger")).violations.map(v=>[v.id,v.nodes[0].target,v.nodes[0].failureSummary]));
            console.log("axe",theme,width,JSON.stringify(issues));
            if(issues.length) throw Error("ledger accessibility");
          }
        }
        await employee.selectOption(".pr-filters [name=reward]","");
        await employee.locator(".pr-row").nth(1).waitFor();
        for(const width of [1440,390]){
          await employee.setViewportSize({width,height:width===390?844:960});
          await employee.evaluate(()=>{document.activeElement.blur();window.scrollTo(0,0)});
          await employee.screenshot({path:dir+"/"+theme+"-"+width+"-overview.png",fullPage:true,animations:"disabled"});
        }
        await employee.selectOption(".pr-filters [name=reward]","paid");
        await employee.locator(".pr-row").nth(1).waitFor({state:"detached"});
        await employee.locator(".pr-row button").click();
        await employee.getByText(/ثبت پرداخت ·/).waitFor();
      }
      await changeTheme(employee,"light");
      await employee.setViewportSize({width:390,height:900});
    }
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
    await press(employee, "لغو لینک");
    await press(employee, "تأیید لغو لینک");
    await wait(employee, "لینک لغو شد.");
    await guest.goto(url);
    await guest.locator(".opening-warning").waitFor();
    await evidence(guest,"revoked");
    await employee.route("**/personal/summary/",route=>route.fulfill({status:403,json:{detail:"denied"}}));
    await press(employee, "پیگیری معرفی");
    await wait(employee,"دسترسی به معرفی‌های شخصی فعال نیست.");
    const selected = employee.locator(".ref-nav [aria-pressed=true]");
    if(!await selected.evaluate(b=>{
      const r=b.getBoundingClientRect(),nav=b.parentElement.getBoundingClientRect();
      return r.left>=nav.left-1 && r.right<=nav.right+1;
    }))throw Error("active section clipped");
    await evidence(employee,"denied");
    if(await employee.locator(".pr-row").count())throw Error("cached personal rows");
    console.log("browser passed");
  } finally {
    await Promise.all(browser.contexts().map(context=>context.close()));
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
