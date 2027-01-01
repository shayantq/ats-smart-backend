import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiRequest, ApiError } from "../services/apiClient";
import PersonalReferrals from "./PersonalReferrals";

jest.mock("../services/apiClient", () => ({
  ...jest.requireActual("../services/apiClient"),
  apiRequest: jest.fn(),
}));

const item = {
  id: "12345678",
  kind: "direct",
  title: "کارشناس فروش",
  state: "accepted",
  created_at: "2026-12-31T12:00:00Z",
};
const stats = { direct: 1, registrations: 0, applications: 0, hires: 0, clicks: 0, totals: [] };
function mount() {
  const client = new QueryClient();
  const refresh = jest.fn();
  render(
    <QueryClientProvider client={client}>
      <PersonalReferrals scope="example" rewards={false} refreshAccess={refresh}
        labels={{accepted:"پذیرفته"}} formatMoney={v=>v.amount+" "+v.currency}/>
    </QueryClientProvider>
  );
  return client;
}

it("اطلاعات قبلی را پس از لغو مجوز حذف می‌کند", async () => {
  let revoked = false;
  jest.mocked(apiRequest).mockImplementation(async path => {
    if (revoked) throw new ApiError("ممنوع",403);
    return path.includes("summary") ? stats : {items:[item], next:null};
  });
  const client = mount();
  await screen.findByText(item.title);
  revoked = true;
  fireEvent.click(screen.getByRole("button",{name:"تازه‌سازی"}));
  await screen.findByRole("alert");
  await waitFor(()=>expect(screen.queryByText(item.title)).toBeNull());
  expect(client.getQueriesData({queryKey:["personal-referrals"]})).toHaveLength(0);
});

it("نشانگر را با تغییر فیلتر پاک می‌کند و جمع کل را دوباره نمی‌گیرد", async () => {
  const request = jest.mocked(apiRequest);
  request.mockImplementation(async path => {
    if(path.includes("summary")) return stats;
    if(path.includes("stage=accepted")) return {items:[],next:null};
    if(path.includes("cursor=")) return {items:[{...item,title:"دوم"}],next:null};
    return {items:[item],next:"next|page"};
  });
  mount();
  await screen.findByText(item.title);
  fireEvent.click(screen.getByRole("button",{name:"صفحهٔ بعد"}));
  await screen.findByText("دوم");
  fireEvent.change(screen.getByLabelText("همهٔ مراحل"),{target:{value:"accepted"}});
  await screen.findByText(/موردی برای نمایش/);
  const paths=request.mock.calls.map(([url])=>url);
  expect(paths.filter(p=>p.includes("summary"))).toHaveLength(1);
  expect(paths.find(p=>p.includes("stage=accepted"))).not.toContain("cursor=");
});
