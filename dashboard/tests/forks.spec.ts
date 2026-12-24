import { expect, test } from "@playwright/test";

// A fork saved with `trazo fork --save`, shown with the run it came from.
// Needs tests/fixtures/mock_control_plane.py, which serves one: a live
// control plane has no fork unless someone made it.
test("a saved fork shows the change and what followed from it", async ({ page }) => {
  await page.goto("/runs/run_01SMOKE0000000000000000000/replay");

  const card = page.locator(".card", { has: page.getByRole("heading", { name: "Forks" }) });
  const row = card.getByRole("button", { name: /web_search/ });
  await expect(row).toContainText("no results");
  await expect(row).toContainText("1 real call ");
  await expect(row).toContainText("stopped");

  await row.click();
  await expect(card.getByText("results for trazo", { exact: true })).toBeVisible();
  await expect(card.getByText("I will ask a person instead.")).toBeVisible();
  await expect(card.getByText("not allowed", { exact: true })).toBeVisible();
  await expect(card.getByText(/fork stopped at/)).toBeVisible();

  await row.click();
  await expect(card.getByText(/fork stopped at/)).toHaveCount(0);
});
