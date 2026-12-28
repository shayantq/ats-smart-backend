import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { apiRequest } from "../../services/apiClient";
import SuggestedTalent from "./SuggestedTalent";
import JobInvitation from "../../pages/JobInvitation";

jest.mock("../../services/apiClient", () => ({ apiRequest: jest.fn() }));
const api = jest.mocked(apiRequest);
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
