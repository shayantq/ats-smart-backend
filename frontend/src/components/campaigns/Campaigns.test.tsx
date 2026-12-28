import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { apiRequest } from "../../services/apiClient";
import Campaigns from "./Campaigns";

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
