import { randomUUID } from "node:crypto";
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { apiRequest } from "../services/apiClient";
import ReferralRewards from "./ReferralRewards";

jest.mock("../services/apiClient", () => ({
  ...jest.requireActual("../services/apiClient"),
  apiRequest: jest.fn(),
}));

Object.defineProperty(crypto, "randomUUID", { value: randomUUID, configurable: true });

it.each([true, false])(
  "پاسخ نامعلوم و بازخوانی وضعیت قبل از تکرار، ثبت قبلی %s",
  async (committed) => {
    const client = new QueryClient();
    const invalidation = jest.spyOn(client, "invalidateQueries");
    const commands: string[] = [];
    const request = jest.mocked(apiRequest);
    const sequence: string[] = [];
    request.mockImplementation(async (_, opts) => {
      if (opts?.method === "PUT") {
        sequence.push("write");
        commands.push(String(opts.body));
        if (commands.length === 1) throw new Error("قطع ارتباط");
        return {};
      }
      sequence.push("read");
      const paid = committed && commands.length > 0;
      return {
        finance: true,
        totals: [],
        items: [
          {
            referral_id: "abc12345",
            amount: "1234.5678",
            currency: "USD",
            state: paid ? "paid" : "approved",
            hired_at: "2026-12-10",
            due_at: "2026-12-11",
            history: [],
            action_count: paid ? 3 : 2,
            actions: paid
              ? [
                  {
                    action: "paid",
                    actor: "finance1",
                    at: "2026-12-12",
                    operation_id: JSON.parse(commands[0]).operation_id,
                  },
                ]
              : [],
          },
        ],
      };
    });
    render(
      <QueryClientProvider client={client}>
        <ReferralRewards scope="tenant-hr" />
      </QueryClientProvider>,
    );
    const input = await screen.findByLabelText("شناسهٔ مرجع پرداخت انجام‌شده");
    const dialog = document.querySelector("dialog")!;
    dialog.showModal = () => dialog.setAttribute("open", "");
    dialog.close = () => dialog.removeAttribute("open");
    fireEvent.change(input, { target: { value: "TEST-234" } });
    fireEvent.click(document.querySelector("input[type=checkbox]")!);
    fireEvent.submit(input.closest("form")!);
    expect(commands).toHaveLength(0);
    fireEvent.click(await screen.findByText("ثبت پرداخت انجام‌شده"));
    fireEvent.click(await screen.findByText("بررسی و تکرار امن"));
    await screen.findByText("عملیات ثبت شد.");
    expect(sequence.slice(0, 3)).toEqual(["read", "write", "read"]);
    expect(commands).toHaveLength(committed ? 1 : 2);
    expect(new Set(commands).size).toBe(1);
    expect(JSON.parse(commands[0])).toMatchObject({
      expected_state: "approved",
      expected_actions: 2,
      reference: "TEST-234",
      operation_id: expect.any(String),
    });
    expect(invalidation).toHaveBeenCalledWith({ queryKey: ["ref-management"] });
  },
);
