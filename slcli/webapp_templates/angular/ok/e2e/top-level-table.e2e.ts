import { expect, test, type Locator } from "@playwright/test";

const useHash: boolean = {{ROUTER_USE_HASH}};

test("top-level table", async ({ page }) => {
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
  await page.goto(useHash ? "/#/top-level-table" : "/top-level-table");
  const table = page.getByRole("treegrid", { name: "Demo records" });
  const sticky = page.locator("ok-fv-sticky-header");
  const stickyShown = () =>
    sticky.evaluate((el) => !el.shadowRoot?.querySelector<HTMLElement>(".sticky-header")?.hidden);
  const toolbar = page.getByRole("toolbar", { name: "Record actions" });
  const search = toolbar.getByRole("textbox", { name: "Search records" });
  const add = toolbar.getByRole("button", { name: "New record", exact: true });
  const refresh = toolbar.getByRole("button", { name: "Refresh records", exact: true });
  await table.getByRole("cell", { name: "Calibration overview", exact: true }).waitFor();
  await page.evaluate(() => window.scrollTo(0, 0));
  const tiles = page.locator(".top-level-table__header ok-fv-summary-panel-tile");
  assert((await tiles.count()) === 4, "Expected four summary tiles");
  assert(
    await tiles.evaluateAll((els: (HTMLElement & { textPosition: string })[]) =>
      els.every((el) => {
        const count = el.shadowRoot?.querySelector(".count")?.getBoundingClientRect();
        const label = el.shadowRoot?.querySelector(".label")?.getBoundingClientRect();
        return el.textPosition === "under" && !!count && !!label && label.top >= count.bottom;
      }),
    ),
    "Full summary tile labels must sit below their counts",
  );
  assert(
    (
      await tiles.evaluateAll((els: (HTMLElement & { count: number; label: string })[]) =>
        els.map((el) => `${el.count} ${el.label}`),
      )
    ).join() === "48 All records,16 Validation,16 Manufacturing,16 Operations",
    "Expected 48 demo records split across three workspaces",
  );
  const gray = (selector: string) =>
    page.locator(selector).evaluate((el) => {
      const probe = document.createElement("span");
      probe.style.color = getComputedStyle(el).getPropertyValue(
        "--ni-nimble-header-background-color",
      );
      el.append(probe);
      const color = getComputedStyle(probe).color;
      probe.remove();
      return getComputedStyle(el).backgroundColor === color;
    });
  assert(
    await gray(".top-level-table__header"),
    "Summary header must use the gray header background",
  );
  await tiles.filter({ hasText: "Manufacturing" }).click();
  await table
    .getByRole("cell", { name: "Calibration overview", exact: true })
    .waitFor({ state: "hidden" });
  await table.getByRole("cell", { name: "Production health", exact: true }).waitFor();
  assert(
    await tiles.nth(2).evaluate((el: HTMLElement & { selected: boolean }) => el.selected),
    "Clicked tile should be selected",
  );
  await tiles.first().click();
  await table.getByRole("cell", { name: "Calibration overview", exact: true }).waitFor();
  assert(!(await stickyShown()), "Sticky header should start hidden");
  assert(
    (await page.locator("ok-fv-sticky-header ok-fv-toolbar").count()) === 0,
    "Toolbar must stay out of the sticky header",
  );
  await page.evaluate(() => window.scrollTo(0, 900));
  await page.waitForFunction(
    () =>
      !document
        .querySelector("ok-fv-sticky-header")
        ?.shadowRoot?.querySelector<HTMLElement>(".sticky-header")?.hidden,
  );
  assert(
    (await page
      .locator(".top-level-table__sticky ok-fv-summary-panel")
      .evaluate((el: HTMLElement & { size: string }) => el.size)) === "compact",
    "Sticky summary should be compact",
  );
  assert(
    await gray(".top-level-table__sticky"),
    "Sticky summary must use the gray header background",
  );
  assert(
    (await sticky.evaluate(
      (el) => el.shadowRoot?.querySelector(".sticky-header")?.getBoundingClientRect().top,
    )) === 0,
    "Compact header should stick to the top",
  );
  assert((await box(toolbar)).y < 0, "Toolbar should scroll away with the page");
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForFunction(
    () =>
      document
        .querySelector("ok-fv-sticky-header")
        ?.shadowRoot?.querySelector<HTMLElement>(".sticky-header")?.hidden,
  );
  assert((await table.getByRole("columnheader").count()) === 4, "Expected four columns");
  for (const name of ["Name", "Created by", "Workspace", "Updated"]) {
    await table.getByRole("columnheader", { name, exact: true }).waitFor();
  }
  assert(
    (await page
      .locator("ok-fv-search-input")
      .evaluate((el: HTMLElement & { appearance: string }) => el.appearance)) === "underline",
    "Search must use underline appearance",
  );
  assert(
    await toolbar.evaluate((el) => {
      const style = getComputedStyle(el);
      const token = getComputedStyle(el)
        .getPropertyValue("--ni-nimble-divider-background-color")
        .trim();
      const probe = document.createElement("span");
      probe.style.color = token;
      el.append(probe);
      const color = getComputedStyle(probe).color;
      probe.remove();
      return (
        style.borderBottomWidth === "1px" &&
        style.borderBottomStyle === "solid" &&
        style.borderBottomColor === color
      );
    }),
    "Toolbar must use a 1px divider token border",
  );
  assert(
    (await page.locator(".top-level-table > nimble-table + p").count()) === 0,
    "Table footer must be removed",
  );
  const toggle = page.getByRole("switch", { name: "Dark theme", exact: true });
  const provider = page.locator("nimble-theme-provider");
  const previous = await provider.evaluate((el: HTMLElement & { theme: string }) => el.theme);
  await toggle.click();
  await page.waitForFunction(
    (initial) =>
      document.querySelector<HTMLElement & { theme: string }>("nimble-theme-provider")?.theme !==
      initial,
    previous,
  );
  await toggle.click();
  await page.waitForFunction(
    (initial) =>
      document.querySelector<HTMLElement & { theme: string }>("nimble-theme-provider")?.theme ===
      initial,
    previous,
  );
  assert(
    await page
      .locator("ok-fv-toolbar > nimble-button[slot=end]")
      .evaluate((el: HTMLElement & { contentHidden: boolean }) => el.contentHidden),
    "Refresh must be icon-only with an accessible label",
  );
  const left = await box(add);
  const right = await box(refresh);
  assert(
    left.x < (await box(search)).x && left.y < right.y + right.height,
    "Primary action and search/refresh should share the toolbar",
  );
  await search.fill("  aLeX  ");
  await table.getByRole("cell", { name: "Calibration overview", exact: true }).waitFor();
  await table
    .getByRole("cell", { name: "Production health", exact: true })
    .waitFor({ state: "hidden" });
  await search.fill("manufacturing");
  await table.getByRole("cell", { name: "Production health", exact: true }).waitFor();
  await search.fill("no matching records");
  await page.getByRole("status").filter({ hasText: "No records match" }).waitFor();
  await search.fill("");
  await add.click();
  await table.getByRole("cell", { name: "New record 49", exact: true }).waitFor();
  await refresh.click();
  await table
    .getByRole("cell", { name: "New record 49", exact: true })
    .waitFor({ state: "hidden" });
  await page.setViewportSize({ width: 445, height: 800 });
  assert(
    (await add.isVisible()) && (await search.isVisible()) && (await refresh.isVisible()),
    "Toolbar controls disappeared on a narrow viewport",
  );
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await page.getByRole("link", { name: "Top-level Table", exact: true }).click();
  await table.getByRole("cell", { name: "Asset inventory", exact: true }).waitFor();
  assert(issues.length === 0, `Browser errors: ${issues.join("; ")}`);
});
