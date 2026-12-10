const { createRequire } = require("node:module");
const { join } = require("node:path");
const { chromium, expect } = createRequire(join(process.cwd(), "package.json"))("@playwright/test");

async function main() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const failures = [];
    page.on("pageerror", (error) => failures.push(error.message));
    page.on("response", (response) => {
      if (response.status() >= 400 && new URL(response.url()).origin === new URL(process.argv[2]).origin) {
        failures.push(`${response.status()} ${response.url()}`);
      }
    });
    await page.goto(process.argv[2]);
    await page.getByRole("link", { name: "Master Detail", exact: true }).click();
    await expect(page.getByRole("heading", { name: "NI-DAQ-001" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: "NI-DAQ-001" })).toBeVisible();
    expect(failures).toEqual([]);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
