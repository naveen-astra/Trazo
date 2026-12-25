import { expect, test } from "@playwright/test";

const RUNS = "/runs";

test("the theme follows the system until one is picked, then stays picked", async ({ page }) => {
  const root = page.locator("html");
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(RUNS);
  await expect(root).toHaveAttribute("data-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(root).toHaveAttribute("data-theme", "dark");

  await page.getByRole("button", { name: "Switch to the light theme" }).click();
  await expect(root).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "light");

  await page.goto("/settings");
  await page.getByRole("radio", { name: "System" }).click();
  await expect(root).toHaveAttribute("data-theme", "dark");
});

// A flash of the wrong theme: the page must be right before the app runs.
test("the picked theme is set before the app loads", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => localStorage.setItem("trazo-theme", "dark"));
  await page.route(/\/(src\/main|assets\/index)[^/]*\.(tsx|js)/, (route) => route.abort());
  await page.goto(RUNS);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});
