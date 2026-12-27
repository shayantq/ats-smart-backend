import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import SourceReport from "./SourceReport";
import { fetchSources } from "../../services/analyticsApi";
import { useAppSelector } from "../../store/hooks";

jest.mock("../../services/analyticsApi", () => ({ fetchSources: jest.fn() }));
jest.mock("../../store/hooks", () => ({ useAppSelector: jest.fn() }));
jest.mock("../../services/sourcingApi", () => ({ pools: async () => [], states: {}, methods: {} }));

function show(role: string) {
  jest.mocked(useAppSelector).mockReturnValue({ id: "manager", role, tenant_id: "one" });
  render(<QueryClientProvider client={new QueryClient()}><SourceReport jobId="job" /></QueryClientProvider>);
}

test("فیلتر منبع و محدوده آگهی", async () => {
  jest.mocked(fetchSources).mockResolvedValue({ start: "2026-01-01", end: "2026-01-30", series: [], bucket: "day", items: [{
    sourced: 2, duplicates: 0, departures: 0, hired_candidates: 0,
    source: "linkedin", candidates: 2, applicants: 1, application_rate: 50, applications: 1, hires: 0,
    hire_rate: 0, submitted: 1, submitted_hires: 0, memberships: 0, pool_candidates: 0,
    pool_applications: 0, pool_hires: 0, imports: 2, accepted: 2, merges: 0, pdf: 1, json: 1, api: 0,
    failed: 0, conflicts: 0,
  }] });
  show("HR_Manager");
  expect((await screen.findAllByText(/۵۰٪/)).length).toBeGreaterThan(0);
  fireEvent.change(screen.getByRole("combobox", { name: /منبع جذب/ }), { target: { value: "linkedin" } });
  await waitFor(() => expect(fetchSources).toHaveBeenCalledWith(
    { start: "", end: "", job_id: "job", source: "linkedin" }
  ));
  fireEvent.change(screen.getByLabelText("از تاریخ"), { target: { value: "2026-02-01" } });
  fireEvent.change(screen.getByLabelText("تا تاریخ"), { target: { value: "2026-01-01" } });
  expect(screen.getByRole("alert")).toBeInTheDocument();
});

test("عدم دریافت آمار توسط مصاحبه‌کننده", () => {
  jest.mocked(fetchSources).mockClear();
  show("Interviewer");
  expect(fetchSources).not.toHaveBeenCalled();
});
