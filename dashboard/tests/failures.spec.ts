import { expect, test } from "@playwright/test";

const RUN = "run_01SMOKE0000000000000000000";
const ERROR = { type: "httpx.ReadTimeout", message: "no answer from the shop" };

interface Mocked {
  kind: string;
  payload: Record<string, unknown>;
}

// The mock control plane's run and fork, with their tool call made to fail.
test("a failed call says how it failed", async ({ page }) => {
  await page.route(`**/v1/live/runs/${RUN}*`, async (route) => {
    const response = await route.fetch();
    const body = (await response.text()).replace(/^data: (.*)$/gm, (_line, data: string) => {
      const event = JSON.parse(data) as Mocked;
      if (event.kind === "tool.call") {
        event.payload = { ...event.payload, result: null, status: "error", error: ERROR };
      }
      return `data: ${JSON.stringify(event)}`;
    });
    await route.fulfill({ response, body });
  });
  await page.goto(`/runs/${RUN}`);
  await page.getByRole("tab", { name: "Timeline" }).click();

  const call = page.locator(".timeline__event", { hasText: "tool.call" });
  await expect(call).toContainText("failed");
  await expect(page.locator(".timeline__event", { hasText: "llm.call" })).not.toContainText(
    "failed",
  );
  await call.click();
  const drawer = page.getByRole("dialog", { name: "payload for tool.call" });
  await expect(drawer.getByText("failed: ReadTimeout: no answer from the shop")).toBeVisible();
});

test("a fork shows a call that was made to fail", async ({ page }) => {
  await page.route("**/v1/**fork**", async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { forks?: object[] };
    const change = {
      seq: 5,
      kind: "tool.call",
      name: "web_search",
      recorded: "results for trazo",
      changed_to: null,
      changed_to_error: "TimeoutError: no answer",
    };
    const json = body.forks
      ? { forks: body.forks.map((fork) => ({ ...fork, forked_at: change })) }
      : { ...body, forked_at: change };
    await route.fulfill({ response, json });
  });
  await page.goto(`/runs/${RUN}/replay`);

  const row = page.getByRole("button", { name: /web_search/ });
  await expect(row).toContainText("TimeoutError: no answer");
  await row.click();
  await expect(page.locator(".fork-detail__change")).toContainText("TimeoutError: no answer");
});
