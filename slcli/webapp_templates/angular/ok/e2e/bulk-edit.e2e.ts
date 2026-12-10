import { expect, test, type Locator } from "@playwright/test";

const useHash: boolean = {{ROUTER_USE_HASH}};

test("bulk edit", async ({ page }) => {
  const assert = (condition: unknown, message: string) => expect(condition, message).toBeTruthy();
  const issues: string[] = [];
  const box = async (locator: Locator) => {
    const value = await locator.boundingBox();
    if (!value) throw new Error("Expected a visible element");
    return value;
  };
  page.on("pageerror", (error) => issues.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") issues.push(message.text());
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto(useHash ? "/#/bulk-edit" : "/bulk-edit");
  const table = page.getByRole("treegrid", { name: "Demo records", exact: true });
  const row = (name: string) => table.getByRole("row").filter({ hasText: name });
  const actions = page.getByRole("toolbar", { name: "Bulk edit actions" });
  const tools = page.getByRole("toolbar", { name: "Inventory actions" });
  const bar = page.locator("ok-fv-edit-commit-bar");
  const save = actions.getByRole("button", { name: "Save", exact: true });
  const revert = actions.getByRole("button", { name: "Revert", exact: true });
  const deselect = actions.getByRole("button", { name: "Deselect all", exact: true });
  const search = tools.getByRole("textbox", { name: "Search items" });
  await row("Oscilloscope").waitFor();
  for (const toolbar of [actions, tools]) {
    assert(
      await toolbar.evaluate((el) => {
        const style = getComputedStyle(el);
        const probe = document.createElement("span");
        probe.style.color = "var(--ni-nimble-divider-background-color)";
        el.append(probe);
        const expected = getComputedStyle(probe).color;
        probe.remove();
        return (
          style.borderBottomWidth === "1px" &&
          style.borderBottomStyle === "solid" &&
          style.borderBottomColor === expected
        );
      }),
      "Missing divider border",
    );
  }
  assert(
    (await tools
      .locator("ok-fv-search-input")
      .evaluate((el: HTMLElement & { appearance: string }) => el.appearance)) === "underline",
    "Search is not underlined",
  );
  assert(
    await tools
      .locator("nimble-button.bulk-edit__collapse")
      .evaluate((el: HTMLElement & { contentHidden: boolean }) => el.contentHidden),
    "Collapse must be icon-only",
  );
  assert(
    await bar
      .locator("nimble-button")
      .evaluate((el: HTMLElement & { contentHidden: boolean }) => el.contentHidden),
    "View must be icon-only",
  );
  assert(
    (await save.isDisabled()) && (await revert.isDisabled()) && (await deselect.isDisabled()),
    "Initial actions should be disabled",
  );
  await row("Oscilloscope").getByRole("checkbox").click();
  await page.getByRole("heading", { name: "Edit - 1 selected" }).waitFor();
  await row("Multimeter").getByRole("checkbox").click();
  await page.getByRole("heading", { name: "Edit - 2 selected" }).waitFor();
  const location = page
    .locator("ok-fv-bulk-edit-field")
    .filter({ has: page.getByRole("textbox", { name: /^Location/ }) });
  const input = location.getByRole("textbox");
  assert(
    (await location.evaluate((el: HTMLElement & { status: string }) => el.status)) === "mixed",
    "Mixed values not shown",
  );
  await input.fill(" ");
  assert(await save.isDisabled(), "Blank input must not schedule an update");
  await location.getByRole("button", { name: "Clear Location" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement & { status: string }>("ok-fv-bulk-edit-field")?.status ===
      "will-clear",
  );
  await location.getByRole("button", { name: "Reset Location" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement & { status: string }>("ok-fv-bulk-edit-field")?.status ===
      "mixed",
  );
  await input.fill("Lab C");
  await search.fill("Oscilloscope");
  await page.getByText("1 visible; 2 selected; 2 with pending changes", { exact: true }).waitFor();
  assert(
    (await bar.evaluate(
      (el: HTMLElement & { hiddenAffectedRowCount: number }) => el.hiddenAffectedRowCount,
    )) === 1,
    "Hidden selection missing",
  );
  await deselect.click();
  await page.getByRole("button", { name: "Keep editing" }).click();
  assert((await input.inputValue()) === "Lab C", "Cancel lost edits");
  await deselect.click();
  await page.getByRole("button", { name: "Discard changes" }).click();
  await page.getByRole("heading", { name: "Edit - 0 selected" }).waitFor();
  assert(await save.isDisabled(), "Discard retained changes");
  await search.fill("");
  await row("Multimeter").waitFor();
  await row("Oscilloscope").getByRole("checkbox").click();
  await page.getByRole("heading", { name: "Edit - 1 selected" }).waitFor();
  await input.fill("Draft");
  const infoSearch = page.getByRole("textbox", { name: "Search info", exact: true });
  await infoSearch.fill("  locATION ");
  assert(await input.isVisible(), "Field label search should be case-insensitive and trimmed");
  assert(
    !(await page.getByRole("textbox", { name: /^Owner/ }).isVisible()),
    "Edit search did not hide Owner",
  );
  await bar.getByRole("button", { name: "View selected records" }).click();
  await page.getByRole("heading", { name: "View - 1 selected" }).waitFor();
  const detailRows = page.locator(".bulk-edit__details > div:visible");
  assert((await detailRows.count()) === 1, "View mode lost field filter");
  assert((await detailRows.locator("dt").textContent()) === "Location", "Wrong detail row");
  assert(
    (await detailRows.locator("dd").textContent()) === "Draft",
    "View did not retain draft value",
  );
  assert(
    await detailRows.evaluateAll((rows) =>
      rows.every((row) => {
        const style = getComputedStyle(row);
        return (
          style.display === "grid" &&
          style.borderBottomWidth === "1px" &&
          row.getBoundingClientRect().height === 40 &&
          Number(getComputedStyle(row.querySelector("dt") ?? row).fontWeight) >= 600
        );
      }),
    ),
    "Expected 40px two-column divided rows with bold labels",
  );
  await infoSearch.fill("validation");
  assert((await detailRows.locator("dt").textContent()) === "Owner", "Value search failed");
  await infoSearch.fill("unmatched");
  await page.getByText("No fields match the search.", { exact: true }).waitFor();
  await infoSearch.fill("");
  assert((await detailRows.count()) === 2, "Clearing search did not restore fields");
  await bar.getByRole("button", { name: "Edit selected records" }).click();
  assert((await input.inputValue()) === "Draft", "View mode lost edits");
  await tools.getByRole("button", { name: "Collapse edit pane" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement & { position: number; collapsed: boolean }>(
        "ok-fv-split-layout",
      )?.collapsed,
  );
  assert(
    (await tools.locator("nimble-icon-arrow-left-two-rectangles").count()) === 1,
    "Expand icon missing",
  );
  await tools.getByRole("button", { name: "Expand edit pane" }).click();
  assert(
    (await tools.locator("nimble-icon-arrow-right-two-rectangles").count()) === 1,
    "Collapse icon missing",
  );
  assert((await input.inputValue()) === "Draft", "Collapse lost edits");
  await revert.click();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement & { status: string }>("ok-fv-bulk-edit-field")?.status ===
      "unchanged",
  );
  await input.fill("Lab C");
  assert(
    (await page.getByRole("checkbox", { name: "Fail next demo save" }).count()) === 0,
    "Fail save option should be removed",
  );
  await save.click();
  await row("Oscilloscope").getByText("Lab C", { exact: true }).waitFor();
  await row("Multimeter").getByText("Lab B", { exact: true }).waitFor();
  const splitter = page.getByRole("separator", { name: "Resize panes" });
  const before = await page
    .locator("ok-fv-split-layout")
    .evaluate((el: HTMLElement & { position: number }) => el.position);
  await splitter.focus();
  await splitter.press("ArrowLeft");
  await page.waitForFunction(
    (initial) =>
      (document.querySelector<HTMLElement & { position: number; collapsed: boolean }>(
        "ok-fv-split-layout",
      )?.position ?? initial) < initial,
    before,
  );
  await page.getByRole("switch", { name: "Dark theme" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement & { theme: string }>("nimble-theme-provider")?.theme ===
      "dark",
  );
  const border = await tools.evaluate((el) => getComputedStyle(el).borderBottomColor);
  assert(border !== "rgba(0, 0, 0, 0)" && border !== "transparent", "Dark divider missing");
  await page.setViewportSize({ width: 445, height: 800 });
  assert((await box(page.locator(".bulk-edit__secondary"))).width >= 300, "Editor too narrow");
  assert(issues.length === 0, `Browser errors: ${issues.join("; ")}`);
});
