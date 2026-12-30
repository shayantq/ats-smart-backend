// Isolated local stack and synthetic mailboxes only.
const { chromium, expect } = require("@playwright/test");
const mail = "http://127.0.0.1:" + Number(process.env.MAILPIT_PORT) + "/api/v1";
const sourced=process.env.E2E_SOURCE==="1";
const recipient=sourced?"source@example.org":"talent@example.org";
async function main() {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(30000);
    page.on("response", r => { if (r.status()>=400) console.log(r.status(),new URL(r.url()).pathname); });
    const button = name => page.getByRole("button",{name,exact:true});
    const login = async email => {
      await page.locator("#login-email").fill(email);
      await page.locator("#login-password").fill(process.env.E2E_PASSWORD);
      await button("ورود").click();
    };
    await page.goto("http://localhost:5173/");
    await login("hr@example.org");
    await page.getByRole("link",{name:"استعدادهای پیشنهادی"}).click();
    await button("دعوت به همکاری").first().click();
    await button("تأیید ارسال دعوت").click();
    await expect(page.getByText("دعوت در صف ارسال قرار گرفت.")).toBeVisible();
    console.log("queued");
    let token;
    await expect.poll(async () => {
      const items = (await (await fetch(mail+"/messages")).json()).messages;
      for(const row of items) {
        if(row.Subject!=="دعوت به همکاری" || row.To[0].Address!==recipient) continue;
        const msg=await (await fetch(mail+"/message/"+row.ID)).json();
        token=msg.Text.match(/#job-invite=([a-f0-9.]+)/)?.[1];
        if(token) return true;
      }
      return false;
    },{timeout:45000}).toBe(true);
    console.log("mail received");
    await page.getByLabel(/حساب کاربری/).click();
    await button("خروج").click();
    await page.goto("http://localhost:5173/?review=1#job-invite="+token);
    await page.setViewportSize({width:390,height:844});
    if(sourced){
      await page.getByText(/کارجو هستید و حساب ندارید/).click();
      await page.locator("#register-email").fill(recipient);
      await page.locator("#register-password").fill(process.env.E2E_PASSWORD);
      await page.getByRole("checkbox").check();
      await button("ثبت‌نام").click();
    }
    await login(recipient);
    await button("پذیرش دعوت").click();
    await button("تأیید و ثبت درخواست").click();
    await expect(page.getByText(/درخواست استخدام شما ثبت شد/)).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    console.log("accepted");
  } finally { await browser.close(); }
}
main().catch(e=>{ console.error(e.name, e.message.split("\n")[0].split("#")[0]); process.exitCode=1; });
