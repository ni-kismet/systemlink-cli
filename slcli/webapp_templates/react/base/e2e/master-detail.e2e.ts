import { expect, test } from "@playwright/test";

test("master detail", async ({ page }) => {
  const errors: string[] = [];
  const onError = (error: Error) => errors.push(error.message);
  page.on("pageerror", onError);
  const assert = (condition: unknown, message: string) => expect(condition, message).toBeTruthy();
  try {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/#/");
    await page.getByRole("link", { name: "Master Detail", exact: true }).click();
    const filter = page.getByRole("combobox", { name: "Filter devices..." });
    await filter.waitFor();
    assert(
      (await page.locator(".master-detail__master input").count()) === 1,
      "Expected one filter field",
    );
    assert(
      (await page.getByRole("link", { name: "Assets", exact: true }).count()) === 0,
      "Assets link should be removed",
    );
    await page.getByRole("heading", { name: "NI-DAQ-001", exact: true }).waitFor();
    assert((await page.getByRole("option").count()) === 6, "Expected six demo devices");
    await page.getByRole("option", { name: /NI-SCOPE-002/ }).click();
    await page.getByRole("heading", { name: "NI-SCOPE-002", exact: true }).waitFor();
    await page.waitForFunction(
      () =>
        document.querySelector<HTMLInputElement>(".master-detail__edit-grid nimble-text-field")
          ?.value === "Lab B",
    );
    const location = page.getByRole("textbox", { name: "Location" });
    assert((await location.isEditable()) === false, "Fields must start readonly");
    await page.getByRole("button", { name: "Edit details" }).click();
    await location.fill("Review lab");
    await page.getByRole("textbox", { name: "Device ID" }).fill("review-2");
    await page.getByRole("textbox", { name: "Notes" }).fill("Updated notes");
    await page.getByRole("switch", { name: "Include in monitor roster" }).click();
    await page.getByRole("button", { name: "Save details" }).click();
    await page.getByRole("button", { name: "Edit details" }).waitFor();
    await page.waitForFunction(
      () =>
        document.querySelector<HTMLInputElement>(".master-detail__edit-grid nimble-text-field")
          ?.readOnly,
    );
    assert(
      (await location.inputValue()) === "Review lab",
      "Save must retain edits and restore readonly mode",
    );
    await page.getByRole("option", { name: /NI-SWITCH-005/ }).click();
    await page
      .getByText("Review the pending changes before this device returns to the connected roster.")
      .waitFor();
    await page.getByRole("option", { name: /NI-SCOPE-002/ }).click();
    await page.getByRole("heading", { name: "NI-SCOPE-002", exact: true }).waitFor();
    await page.waitForFunction(() => {
      const fields = document.querySelectorAll(".master-detail__edit-grid nimble-text-field");
      return (
        fields[0]?.shadowRoot?.querySelector("input")?.value === "Review lab" &&
        fields[1]?.shadowRoot?.querySelector("input")?.value === "review-2" &&
        document
          .querySelector(".master-detail__detail nimble-text-area")
          ?.shadowRoot?.querySelector("textarea")?.value === "Updated notes"
      );
    });
    assert(
      (await location.inputValue()) === "Review lab",
      "Saved edits must survive selection changes",
    );
    assert(
      (await page.getByRole("textbox", { name: "Device ID" }).inputValue()) === "review-2",
      "Device ID lost",
    );
    assert(
      (await page.getByRole("textbox", { name: "Notes" }).inputValue()) === "Updated notes",
      "Notes lost",
    );
    assert(
      (await page
        .getByRole("switch", { name: "Include in monitor roster" })
        .getAttribute("aria-checked")) === "false",
      "Monitor setting lost",
    );
    await filter.fill("Review lab");
    assert(
      (await page.getByRole("option").count()) === 1,
      "Search must include the updated location",
    );
    await filter.fill("no-match");
    await page.getByRole("status").filter({ hasText: "Adjust the filter" }).waitFor();
    await page.waitForFunction(
      () =>
        document.querySelector<HTMLButtonElement>(".master-detail__toolbar nimble-button")
          ?.disabled,
    );
    await filter.fill("Lab A");
    await page.getByRole("heading", { name: "NI-DAQ-001", exact: true }).waitFor();
    await filter.press("ArrowDown");
    await page.getByRole("heading", { name: "NI-DMM-004", exact: true }).waitFor();
    await page.getByRole("switch", { name: "Dark theme" }).click();
    await page.waitForFunction(
      () => document.querySelector("nimble-theme-provider")?.getAttribute("theme") === "dark",
    );
    assert(
      (await page.locator("nimble-theme-provider").getAttribute("theme")) === "dark",
      "Dark theme did not apply",
    );
    await page.setViewportSize({ width: 390, height: 800 });
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      "Narrow layout overflows",
    );
    await page.reload();
    await page.getByRole("heading", { name: "NI-DAQ-001", exact: true }).waitFor();
    await page.getByRole("option", { name: /NI-SCOPE-002/ }).click();
    await page.getByRole("heading", { name: "NI-SCOPE-002", exact: true }).waitFor();
    await page.waitForFunction(
      () =>
        document
          .querySelector(".master-detail__edit-grid nimble-text-field")
          ?.shadowRoot?.querySelector("input")?.value === "Lab B",
    );
    assert((await location.inputValue()) === "Lab B", "Reload must reset demo edits");
    assert(errors.length === 0, errors.join("\n"));
  } finally {
    page.off("pageerror", onError);
  }
});
