// Run against the isolated HR fixture only. Paid live generation is opt-in.
const {chromium,expect}=require("@playwright/test");
async function main(){
 const browser=await chromium.launch({channel:"msedge"});
 try{
 const page=await browser.newPage();
 page.setDefaultTimeout(12000);
 const button=name=>page.getByRole("button",{name,exact:true});
 page.on("response",r=>{if(r.status()>=400)console.log(r.status(),new URL(r.url()).pathname)});
 await page.goto("http://localhost:5173/");
 await page.locator("#login-email").fill("hr@example.org");
 await page.locator("#login-password").fill(process.env.E2E_PASSWORD);
 await button("ورود").click();
 await page.getByRole("link",{name:"کمپین‌ها"}).click();
 await button("کمپین جدید").click();
 await page.getByLabel("نام کمپین").fill("آزمون "+Date.now());
 await page.getByLabel("Pool",{exact:true}).check();
 await page.getByLabel(/مهارت‌های الزامی/).fill("Python");
 if(process.env.LIVE_COPY==="1"){
 const start=Date.now();
 const response=page.waitForResponse(r=>r.url().endsWith("/campaigns/generate/"),{timeout:100000});
 await button("پیشنهاد متن با هوش مصنوعی").click();
 const r=await response;
 const {tokens,cost,cached}=await r.json();
 console.log({status:r.status(),tokens,cost,cached,ms:Date.now()-start});
 expect(r.ok()).toBeTruthy();
 await button("جایگزینی متن و موضوع").click();
 }else{
 await page.getByLabel("موضوع",{exact:true}).fill("معرفی فرصت‌ها");
 await page.getByLabel("متن پیام").fill("سلام {{name}} از {{organization}}");
 }
 await button("ذخیرهٔ پیش‌نویس").click();
 await button("پیش‌نمایش ایمیل").click();
 await expect(page.getByText(/مخاطبان مجاز فعلی.*۱ نفر/)).toBeVisible();
 await expect(page.frameLocator("iframe[title='نمونهٔ ایمیل']").locator("body")).not.toBeEmpty();
 async function action(name){
 await button(name).click();
 await button("تأیید نهایی").click();
 await expect(button("تأیید نهایی")).toHaveCount(0);
 }
 await action("تأیید محتوا و مخاطبان");
 const live=process.env.DELIVERY_TEST==="1";
 const d=new Date(Date.now()+(live?70000:10800000));
 await page.locator('[type="datetime-local"]').fill(new Date(+d-d.getTimezoneOffset()*60000).toISOString().slice(0,16));
 if(live){
   const api="http://127.0.0.1:51840/api/v1";
   const before=new Set((await (await page.request.get(api+"/messages")).json()).messages.map(m=>m.ID));
   await action("ثبت زمان ارسال");
   const mailbox=async()=> (await (await page.request.get(api+"/messages")).json()).messages
     .find(m=>!before.has(m.ID)&&m.To.some(x=>x.Address==="talent@example.org"));
   await expect.poll(mailbox,{timeout:110000,intervals:[2000]}).toBeTruthy();
   const id=(await mailbox()).ID;
   const msg=await (await page.request.get(api+"/message/"+id)).json();
   const link=kind=>new RegExp('http://localhost:8000/api/v1/campaign-mail/'+kind+'/[?]token=[A-Za-z0-9_=-]+').exec(msg.HTML)?.[0];
   const view=await browser.newPage();
   for(const kind of ["open","click","unsubscribe"]) {
     const url=link(kind);
     if(!url)throw Error("missing "+kind);
     const res=await view.goto(url);
     expect(res.ok()).toBeTruthy();
   }
   await view.getByRole("button",{name:"تأیید لغو اشتراک"}).click();
   await expect(view.getByText(/متوقف شد/)).toBeVisible();
   await expect(page.getByText("لغو اشتراک · ۱ نفر")).toBeVisible({timeout:20000});
   console.log("mailpit engagement passed");
   return;
 }
 for(const name of ["ثبت زمان ارسال","توقف موقت","ادامهٔ کمپین","لغو کمپین"])await action(name);
 await expect(page.getByText("لغو شده · نسخهٔ ۱")).toBeVisible();
 await expect(page.getByText(/گزارش مخاطبان.*۱ نفر/)).toBeVisible();
 await page.setViewportSize({width:390,height:844});
 await page.emulateMedia({colorScheme:"dark"});
 expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
 console.log("campaign lifecycle passed");
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e.message.slice(0,600));process.exitCode=1});
