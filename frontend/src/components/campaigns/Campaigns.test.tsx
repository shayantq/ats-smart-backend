import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { apiRequest } from "../../services/apiClient";
import Campaigns, {templateIssue} from "./Campaigns";

jest.mock("../../services/apiClient", () => ({ apiRequest: jest.fn() }));
jest.mock("../../services/sourcingApi", () => ({ pools: async()=>[{id:"p",name:"استخر"}] }));

test("تفکیک رویداد و گیرنده و پالایش گزارش",async()=>{
 const api=jest.mocked(apiRequest);
 const row={id:"c",revision:2,state:"completed",version:1,
  content:{name:"ارتباط",subject:"موضوع",body:"متن",theme:"teal",audience:{pools:["p"],skills:[],sources:[],min_years:0,job_id:null}}};
 api.mockImplementation(async url=>{
   if(url==="/campaigns/")return {items:[row],next:null};
   if(url.includes("statistics"))return {total:3,state:"completed",enabled:true,groups:[{kind:"registered",state:"sent",total:3}],
     metrics:{accepted:3,delivered:0,trackable:2,applied:0,hired:0},trend:[{kind:"click",people:1,total:4,day:null}]};
   if(url.includes("recipients"))return {items:[],next:null};
   return [];
 });
 render(<QueryClientProvider client={new QueryClient()}><Campaigns jobs={[]} scope="test"/></QueryClientProvider>);
 fireEvent.click(await screen.findByText("ارتباط"));
 fireEvent.click(await screen.findByText("کلیک · ۱ نفر"));
 expect(screen.getByText("۴ رویداد")).toBeInTheDocument();
 expect(api).toHaveBeenCalledWith("/campaigns/c/recipients/?status=&engagement=click");
});

test("دستیار فقط هدف و لحن را دریافت می‌کند و پیش‌نویس خودکار تغییر نمی‌کند",async()=>{
 const api=jest.mocked(apiRequest);
 api.mockImplementation(async url=>url==="/campaigns/sources/"?["manual"]:url==="/campaigns/"?{items:[],next:null}:{subject:"موضوع پیشنهادی",body:"متن پیشنهادی"});
 render(<QueryClientProvider client={new QueryClient()}><Campaigns jobs={[]} scope="test"/></QueryClientProvider>);
 fireEvent.click(screen.getByText("کمپین جدید"));
 fireEvent.click(await screen.findByText("استخر"));
 fireEvent.change(screen.getByLabelText("نام کمپین"),{target:{value:"خصوصی"}});
 fireEvent.click(screen.getByText("پیشنهاد متن با هوش مصنوعی"));
 const apply=await screen.findByText("جایگزینی متن و موضوع");
 expect(api).toHaveBeenCalledWith("/campaigns/generate/",{method:"POST",body:JSON.stringify({goal:"opportunities",tone:"formal"})});
 expect(screen.getByLabelText("موضوع")).toHaveValue("");
 fireEvent.click(apply);
 expect(screen.getByLabelText("موضوع")).toHaveValue("موضوع پیشنهادی");
 expect(screen.queryByText("تأیید نهایی")).toBeNull();
});

test.each(["{{email}}", "{{ name }}", "<script>متن</script>", "<p onclick='x'>پیام</p>", "<p>متن</em>","<br>"])("رد قالب نامعتبر %s", invalid=>{
 expect(templateIssue("دعوت", invalid)).toBeTruthy()
})
test("پذیرش متغیرها و قالب مجاز",()=>{
 expect(templateIssue("خبرهای {{organization}}","<p>سلام {{name}}<br><strong>{{job}}</strong></p>")).toBe("")
 expect(templateIssue("<b>موضوع</b>","سلام")).toBeTruthy()
})
test("تغییر ترکیب مخاطبان با تعداد ثابت، تأیید را متوقف می‌کند",async()=>{
 const api=jest.mocked(apiRequest)
 const row={id:"z",revision:1,state:"draft",version:1,content:{name:"پیش‌نویس تست",subject:"سلام",body:"متن",theme:"teal",audience:{pools:["p"],skills:[],sources:[],min_years:0,job_id:null}}}
 const counts={total:1,registered:1,sourced:0,audience_version:"new"}
 api.mockImplementation(async url=>{
 if(url==="/campaigns/")return {items:[row],next:null}
 if(url.endsWith("preview/"))return {subject:"سلام",html:"<p>متن</p>",audience:{...counts,audience_version:"old"}}
 if(url.endsWith("audience/"))return counts
 if(url.startsWith("/candidate-tags/"))return {items:[],next_cursor:null}
 return []
 })
 render(<QueryClientProvider client={new QueryClient()}><Campaigns jobs={[]} scope="test"/></QueryClientProvider>)
 fireEvent.click(await screen.findByText(row.content.name))
 fireEvent.click(screen.getByText("پیش‌نمایش ایمیل"))
 expect(await screen.findByText(/فهرست مخاطبان عوض شده/)).toBeVisible()
 expect(screen.queryByText("تأیید محتوا و مخاطبان")).toBeNull()
 expect(screen.getByTitle("نمونهٔ ایمیل")).toHaveAttribute("sandbox","")
})
