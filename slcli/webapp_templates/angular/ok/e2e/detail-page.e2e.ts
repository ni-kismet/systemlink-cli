import { expect, test, type Locator } from "@playwright/test";

const useHash: boolean = {{ROUTER_USE_HASH}};

test("detail page", async ({ page }) => {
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
  await page.goto(useHash ? "/#/detail" : "/detail");
  await page.getByRole("heading", { name: "Calibration overview", level: 1 }).waitFor();
  await page.getByRole("region", { name: "Calibration overview" }).waitFor();
  await page.locator(".detail__hero dl").getByText("Alex Morgan").waitFor();
  assert(
    await page
      .locator("ok-fv-dashboard-card.detail__hero")
      .evaluate((el: HTMLElement & { layout: string; corners: string }) => {
        const probe = document.createElement("span");
        probe.style.color = getComputedStyle(el).getPropertyValue(
          "--ni-nimble-section-background-color",
        );
        el.append(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        const shell = getComputedStyle(el.shadowRoot?.querySelector(".card-shell") ?? el);
        return (
          el.layout === "hero" &&
          el.corners === "square" &&
          shell.borderRadius === "0px" &&
          shell.backgroundColor === color &&
          color !== "rgba(0, 0, 0, 0)"
        );
      }),
    "Hero must be a gray ok-fv-dashboard-card with layout=hero and square corners",
  );
  const tabs = page.locator("nimble-tabs");
  for (const name of ["Overview", "Resources", "Comments (2)"]) {
    await tabs.getByRole("tab", { name, exact: true }).waitFor();
  }
  const cards = page.locator(".detail__metrics ok-fv-dashboard-card");
  assert((await cards.count()) === 4, "Expected four overview cards");
  assert(
    (await page.getByRole("img", { name: /trend|Daily|severity/ }).count()) === 4,
    "Expected four labelled charts",
  );
  assert(
    await page
      .locator(".detail__chart.nimble-tanstack-chart")
      .first()
      .evaluate((el) => {
        const style = getComputedStyle(el);
        return (
          style.getPropertyValue("--ts-chart-1").trim() !== "" &&
          style.getPropertyValue("--ts-chart-1") ===
            style.getPropertyValue("--ni-nimble-graph-trace-1-color")
        );
      }),
    "TanStack charts must map --ts-chart-1 to the Nimble graph trace token",
  );
  await tabs.getByRole("tab", { name: "Resources" }).click();
  await cards.first().waitFor({ state: "hidden" });
  const table = page.getByRole("treegrid", { name: "Resources" });
  await table.getByRole("cell", { name: "PXIe-1092 chassis", exact: true }).waitFor();
  await table.getByRole("cell", { name: "Reference DMM", exact: true }).waitFor();
  assert((await table.getByRole("columnheader").count()) === 4, "Expected four resource columns");
  const toolbar = page.getByRole("toolbar", { name: "Resource actions" });
  const search = toolbar.getByRole("textbox", { name: "Search resources" });
  assert(
    await page
      .locator(".detail ok-fv-search-input")
      .evaluate(
        (el: HTMLElement & { appearance: string }) =>
          el.appearance === "underline" && el.slot === "end",
      ),
    "Resource search must be underline and in the end slot",
  );
  const toolbarBox = await box(toolbar);
  const searchBox = await box(search);
  const tableBox = await box(table);
  assert(
    toolbarBox.y + toolbarBox.height <= tableBox.y &&
      searchBox.x > toolbarBox.x + toolbarBox.width / 2,
    "Search must align right in the toolbar above the table",
  );
  await search.fill("  cALIBrated  ");
  await table.getByRole("cell", { name: "Reference DMM", exact: true }).waitFor();
  await table
    .getByRole("cell", { name: "PXIe-1092 chassis", exact: true })
    .waitFor({ state: "hidden" });
  await search.fill("no matching resource");
  await page.getByRole("status").filter({ hasText: "No resources match" }).waitFor();
  await search.fill("");
  await table.getByRole("cell", { name: "PXIe-1092 chassis", exact: true }).waitFor();
  await tabs.getByRole("tab", { name: "Comments (2)" }).click();
  await table.waitFor({ state: "hidden" });
  const thread = page.getByRole("list", { name: "Comments" });
  assert((await thread.locator(":scope > li").count()) === 2, "Expected two seeded comments");
  await thread.locator("strong").filter({ hasText: "nightly calibration" }).waitFor();
  const post = page.getByRole("button", { name: "Post comment" });
  assert(
    await post.evaluate((el: HTMLButtonElement) => el.disabled),
    "Post must be disabled while empty",
  );
  const editor = page.getByRole("textbox", { name: "New comment" });
  await editor.click();
  await page.keyboard.press("ControlOrMeta+b");
  await page.keyboard.type("Looks good");
  await page.keyboard.press("ControlOrMeta+b");
  await page.keyboard.type(" to me");
  await page.waitForFunction(
    () =>
      !document.querySelector<HTMLButtonElement>(".detail nimble-button[slot=footer-actions]")
        ?.disabled,
  );
  await post.click();
  await tabs.getByRole("tab", { name: "Comments (3)" }).waitFor();
  await thread
    .locator(":scope > li")
    .last()
    .locator("strong")
    .filter({ hasText: "Looks good" })
    .waitFor();
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLButtonElement>(".detail nimble-button[slot=footer-actions]")
        ?.disabled,
  );
  assert(
    (await page
      .locator("nimble-rich-text-editor")
      .evaluate((el: HTMLElement & { getMarkdown(): string }) => el.getMarkdown())) === "",
    "Editor markdown must be empty after posting",
  );
  await page.setViewportSize({ width: 445, height: 800 });
  assert((await box(editor)).width > 300, "Editor too narrow on a small viewport");
  await page.setViewportSize({ width: 1280, height: 800 });
  assert(
    await page.locator(".detail__comments").evaluate((el) => {
      const style = getComputedStyle(el);
      return style.paddingLeft === "16px" && style.paddingRight === "16px";
    }),
    "Comment thread needs 16px inline padding",
  );
  assert(issues.length === 0, `Browser errors: ${issues.join("; ")}`);
});
