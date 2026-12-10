const { createRequire } = require("node:module");
const { join } = require("node:path");
const { chromium, expect } = createRequire(join(process.cwd(), "package.json"))("@playwright/test");

async function main() {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ storageState: process.argv[3] });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && /content security policy/i.test(message.text())) {
        errors.push(message.text());
      }
    });
    await page.goto(process.argv[2]);
    let app;
    await expect.poll(async () => {
      for (const frame of page.frames()) {
        if (frame !== page.mainFrame() && await frame.getByRole("link", { name: "Master Detail", exact: true }).count()) {
          app = frame;
          return true;
        }
      }
      return false;
    }, { timeout: 30000 }).toBe(true);

    await app.getByRole("link", { name: "Master Detail", exact: true }).click();
    await expect(app.getByRole("heading", { name: "NI-DAQ-001" })).toBeVisible();
    await app.evaluate(() => location.reload());
    await expect(app.getByRole("heading", { name: "NI-DAQ-001" })).toBeVisible();

    const parent = app.parentFrame().locator("nimble-theme-provider").first();
    const provider = app.locator("nimble-theme-provider").first();
    await expect(parent).toBeAttached();
    const initial = await parent.getAttribute("theme");
    expect(initial).toMatch(/^(light|dark|color)$/);
    const next = initial === "dark" ? "light" : "dark";
    try {
      await expect(provider).toHaveAttribute("theme", initial);
      const color = await provider.evaluate((element) =>
        getComputedStyle(element).getPropertyValue("--ni-nimble-application-background-color").trim()
      );
      expect(color).not.toBe("");
      await parent.evaluate((element, theme) => element.setAttribute("theme", theme), next);
      await expect(provider).toHaveAttribute("theme", next);
      await expect.poll(() => provider.evaluate((element) =>
        getComputedStyle(element).getPropertyValue("--ni-nimble-application-background-color").trim()
      )).not.toBe(color);
    } finally {
      await parent.evaluate((element, theme) => {
        if (theme === null) element.removeAttribute("theme");
        else element.setAttribute("theme", theme);
      }, initial);
    }
    expect(errors).toEqual([]);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
