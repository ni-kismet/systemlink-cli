import { expect, test } from "@playwright/test";

const useHash: boolean = {{ROUTER_USE_HASH}};

test("bulk edit", async ({ page }) => {
  const issues: string[] = [];
  page.on("pageerror", (error) => issues.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") issues.push(message.text());
  });
  await page.goto(useHash ? "/#/bulk-edit" : "/bulk-edit");
  const table = page.getByRole("treegrid", { name: "Demo records", exact: true });
  const row = (name: string) => table.getByRole("row").filter({ hasText: name });
  const save = page
    .getByRole("toolbar", { name: "Bulk edit actions" })
    .getByRole("button", { name: "Save", exact: true });

  await expect(save).toBeDisabled();
  await row("Oscilloscope").getByRole("checkbox").click();
  await expect(page.getByRole("heading", { name: "Edit - 1 selected" })).toBeVisible();
  await page.getByRole("textbox", { name: /^Location/ }).fill("Lab C");
  await expect(save).toBeEnabled();
  await save.click();
  await expect(row("Oscilloscope").getByText("Lab C", { exact: true })).toBeVisible();
  await expect(row("Multimeter").getByText("Lab B", { exact: true })).toBeVisible();
  expect(issues).toEqual([]);
});
