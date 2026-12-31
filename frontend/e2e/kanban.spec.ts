import { STATUS_COLUMNS } from "../src/types/application";
import { cardInColumn, e2eData, expect, openSeededBoard, test } from "./fixtures";

// برچسب ستون‌ها مستقیم از همان منبعی که UI با آن رندر می‌شود (نه کپی دستی)
const COLUMN_LABELS = STATUS_COLUMNS.map((column) => column.label);

test("بورد کانبان: همه‌ی ستون‌ها به ترتیب و هر کارت در ستون درست خودش", async ({ page }) => {
  await openSeededBoard(page);

  const columns = page.getByTestId("kanban-board").getByRole("region");
  await expect(columns).toHaveCount(COLUMN_LABELS.length);
  for (const [index, label] of COLUMN_LABELS.entries()) {
    await expect(columns.nth(index)).toHaveAttribute("aria-label", label);
  }

  await expect(cardInColumn(page, "Draft", "Sara E2E")).toBeVisible();
  await expect(cardInColumn(page, "Screening", "Reza E2E")).toBeVisible();
  // ستون خارج از viewport عمداً کارت نصب‌شده ندارد؛ ابتدا خود ستون به دید می‌آید.
  await page.getByTestId("kanban-column-Offer").scrollIntoViewIfNeeded();
  await expect(cardInColumn(page, "Offer", "Nima E2E")).toBeVisible();
  await expect(cardInColumn(page, "Offer", "Nima E2E")).toContainText("64%");

  // سربرگ: کاربر لاگین‌شده و دکمه‌ی خروج سر جایشان
  await page.getByLabel(/حساب کاربری/).click();
  await expect(page.getByRole("banner")).toContainText(e2eData.hrEmail);
  await expect(page.getByRole("button", { name: "خروج" })).toBeVisible();
});

test("درگ و دراپ مجاز: کارت به مرحله‌ی بعد می‌رود و پس از رفرش هم همان‌جا می‌ماند", async ({ page }) => {
  await openSeededBoard(page);
  const draftCard = cardInColumn(page, "Draft", "Sara E2E");
  await expect(draftCard).toBeVisible();

  // اسکرول خودکار ستون بلند بین فشردن و حرکت ماوس می‌تواند شروع درگ را لغو کند.
  const applied = page.getByTestId("kanban-column-Applied");
  await applied.scrollIntoViewIfNeeded();
  await draftCard.dragTo(applied);

  await expect(page.getByRole("status")).toHaveText("وضعیت Sara E2E با موفقیت به ثبت اولیه تغییر کرد.");
  await expect(cardInColumn(page, "Applied", "Sara E2E")).toBeVisible();
  await expect(cardInColumn(page, "Draft", "Sara E2E")).toHaveCount(0);

  // ماندگاری: تغییر واقعاً در دیتابیس ثبت شده، نه فقط روی صفحه
  await page.reload();
  await page.getByLabel("آگهی شغلی").selectOption({ label: e2eData.jobTitle });
  await expect(cardInColumn(page, "Applied", "Sara E2E")).toBeVisible();
});

test("درگ و دراپ غیرمجاز: پرش از غربالگری به مصاحبه HR (بدون مصاحبه فنی) رد می‌شود و کارت سر جایش برمی‌گردد", async ({
  page,
}) => {
  await openSeededBoard(page);
  const screeningCard = cardInColumn(page, "Screening", "Reza E2E");
  await expect(screeningCard).toBeVisible();

  const hrInterview = page.getByTestId("kanban-column-HR Interview");
  await hrInterview.scrollIntoViewIfNeeded();
  await screeningCard.dragTo(hrInterview);

  await expect(page.getByRole("status")).toHaveText("انتقال Reza E2E به مصاحبه HR طبق قوانین مجاز نیست.");
  await expect(cardInColumn(page, "Screening", "Reza E2E")).toBeVisible();
  await expect(cardInColumn(page, "HR Interview", "Reza E2E")).toHaveCount(0);

  // پس از رفرش هم کارت همچنان در غربالگری است — دیتابیس تغییری نکرده
  await page.reload();
  await page.getByLabel("آگهی شغلی").selectOption({ label: e2eData.jobTitle });
  await expect(cardInColumn(page, "Screening", "Reza E2E")).toBeVisible();
});

test("خروج: کاربر به صفحه‌ی ورود برمی‌گردد", async ({ page }) => {
  await openSeededBoard(page);

  await page.getByLabel(/حساب کاربری/).click();
  await page.getByRole("button", { name: "خروج" }).click();

  await expect(page.getByRole("button", { name: "ورود" })).toBeVisible();
});
