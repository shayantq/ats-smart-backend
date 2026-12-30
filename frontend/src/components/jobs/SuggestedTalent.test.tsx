import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { apiRequest } from "../../services/apiClient";
import SuggestedTalent from "./SuggestedTalent";
import JobInvitation from "../../pages/JobInvitation";

test("پاسخ تکراری مجوز ثبت دوباره نمی‌دهد و شاهد مهارت قابل انتقال حفظ می‌شود",async()=>{
 const person={candidate_id:"c",sourced_id:null,name:"نگار",rank:1,score:57,
 transferable_skills:[{source:"Flask",target:"Django",evidence:"skill"}],can_invite:true,
 evidence:{matched_skills:["Python"],reasons:["تطابق مهارت"],missing_skills:["Django"]}};
 const report={status:"ready",revision:"r",items:[person],invitations:[]};
 api.mockResolvedValueOnce(report).mockRejectedValueOnce({status:409}).mockResolvedValue({...report,items:[{...person,can_invite:false}]});
 show();
 expect(await screen.findByText("Flask")).toBeInTheDocument();
 fireEvent.click(screen.getByText("دعوت به همکاری"));
 fireEvent.click(screen.getByText("تأیید ارسال دعوت"));
 expect(await screen.findByText(/دعوت تکراری/)).toBeInTheDocument();
 await waitFor(()=>expect(screen.queryByText("دعوت به همکاری")).toBeNull());
 expect(api.mock.calls.filter(([url])=>url.endsWith("invite-candidate/"))).toHaveLength(1);
});

test("پیشنهادهای محاسبه قبلی هنگام اجرای نسخه جدید نمایش داده نمی‌شوند",async()=>{
 api.mockResolvedValue({status:"processing",revision:"v2",items:[{name:"پیشنهاد کهنه"}],invitations:[]});
 show();
 expect(await screen.findByText(/در حال تطبیق/)).toBeInTheDocument();
 expect(screen.queryByText("پیشنهاد کهنه")).toBeNull();
});

jest.mock("../../services/apiClient", () => ({ apiRequest: jest.fn() }));
const api = jest.mocked(apiRequest);
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value() { this.setAttribute("open", ""); } });
  Object.defineProperty(HTMLDialogElement.prototype, "close", { configurable: true, value() { this.removeAttribute("open"); } });
});
afterAll(() => {
  delete (HTMLDialogElement.prototype as Partial<HTMLDialogElement>).showModal;
  delete (HTMLDialogElement.prototype as Partial<HTMLDialogElement>).close;
});
beforeEach(() => api.mockReset());

function show(candidate=false) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {candidate ? <JobInvitation token="example" account="owner"/> : <SuggestedTalent jobId="job" scope="company"/>}
  </QueryClientProvider>);
}

test.each([true,false])("ارسال دعوت با تأیید مدیر و رعایت مجوز تماس %s", async allowed=>{
  const data = {status:"ready", revision:"v1",invitations:[], items:[{
    name:"برای آزمون",candidate_id:"a",sourced_id:null,rank:1,score:72,can_invite:allowed,
    evidence:{matched_skills:["Python"],missing_skills:["Flask"],reasons:["تطابق مهارت"]},
  }]};
  api.mockResolvedValue(data);
  show();
  expect(await screen.findByText("برای آزمون")).toBeInTheDocument();
  if (!allowed) {
    expect(screen.queryByText("دعوت به همکاری")).toBeNull();
    return;
  }
  fireEvent.click(screen.getByText("دعوت به همکاری"));
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("تأیید ارسال دعوت"));
  await waitFor(()=>expect(api).toHaveBeenCalledWith("/jobs/job/invite-candidate/",
    expect.objectContaining({ method:"POST",body:JSON.stringify({revision:"v1",candidate_id:"a",sourced_id:null})})));
});

test.each([
  ["پذیرش دعوت","تأیید و ثبت درخواست","accept"],
  ["رد دعوت","تأیید رد دعوت","reject"],
  ["توقف دعوت‌های این سازمان","تأیید توقف دعوت‌ها","block"],
])("تصمیم صریح کارجو برای %s",async (label,confirm,action)=>{
  api.mockResolvedValue({title:"توسعه‌دهنده",skills:[],expires_at:"2030-01-01T00:00:00Z"});
  show(true);
  fireEvent.click(await screen.findByText(label));
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText(confirm));
  await waitFor(()=>expect(api).toHaveBeenCalledWith("/job-invitations/"+action+"/",
    expect.objectContaining({body:"example",method:"POST"})));
});
