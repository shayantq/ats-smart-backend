import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PdfPicker } from "./WorkspaceUI";

test("فایل نامعتبر تا اصلاح انتخاب از فرم حذف می‌شود", async () => {
  const receive = jest.fn();
  render(<PdfPicker label="رزومه" mb={3} onFile={receive} />);
  const input = screen.getByLabelText("رزومه");
  fireEvent.change(input, { target: { files: [new File(["x"], "bad.txt")] } });
  expect(receive).toHaveBeenLastCalledWith(null);
  expect(input).toBeInvalid();
  expect(screen.getByRole("alert")).toBeVisible();
  fireEvent.change(input, {
    target: { files: [new File([new Uint8Array(3145729)], "big.pdf")] },
  });
  expect(screen.getByRole("alert")).toHaveTextContent("حجم");
  await userEvent.click(screen.getByText("پاک کردن انتخاب"));
  expect(input).toBeValid();
});

test("انتخاب و بازنشانی رزومه با فرم هماهنگ است", async () => {
  render(
    <form>
      <PdfPicker label="رزومه" name="resume" mb={3} />
      <button type="reset">بازنشانی</button>
    </form>,
  );
  const file = new File(["%PDF"], "رزومه.pdf", { type: "application/pdf" });
  await userEvent.upload(screen.getByLabelText("رزومه"), file);
  expect(screen.getByText("رزومه.pdf")).toBeVisible();
  await userEvent.click(screen.getByText("بازنشانی"));
  expect(screen.queryByText("رزومه.pdf")).not.toBeInTheDocument();
});
