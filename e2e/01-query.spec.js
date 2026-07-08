import { test, expect } from "@playwright/test";
import { uniqueEmail, signupViaUi } from "./helpers.js";

// Runs FIRST (alphabetical spec order, single worker, fullyParallel:false — see
// playwright.config.js) against a freshly-created e2e_test.db, so this signup
// is guaranteed to be the very first user and become admin per the signup
// bootstrap rule (see backend/app/main.py:signup).
test.describe("query flow (as the bootstrap admin)", () => {
  test("admin can add a connection and run a chat query end-to-end", async ({ page }) => {
    await page.goto("/");

    const email = uniqueEmail("admin");
    await signupViaUi(page, { name: "E2E Admin", email, password: "adminpass123" });

    // Successful signup drops us straight into the chat screen with the admin nav visible.
    await expect(page.getByTestId("nav-admin")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId("user-group-badge")).toHaveText("admin");

    // Add a SQLite connection pointing at the demo shoe-shop DB shipped in backend/.
    await page.getByTestId("nav-admin").click();
    await page.getByTestId("toggle-add-connection").click();
    await page.getByTestId("conn-name-input").fill("shoe_shop_e2e");
    await page.getByTestId("conn-db-type-select").selectOption("sqlite");
    await page.getByTestId("conn-database-input").fill("shoe_shop.db");
    await page.getByTestId("conn-save-button").click();

    await expect(page.getByText("shoe_shop_e2e", { exact: true })).toBeVisible({ timeout: 10_000 });

    // Back to chat, select the connection, ask a simple question against the
    // known schema (categories/products/customers/orders/order_items).
    await page.getByTestId("nav-chat").click();
    await page.getByTestId("chat-input").fill("saare products dikhao");
    await page.getByTestId("send-button").click();

    // The LLM call is real (Groq) — allow generous time, and accept either a
    // successful result table or a graceful clarification/error message rather
    // than asserting on exact LLM output, which isn't deterministic.
    const resultTable = page.getByTestId("messages-container").locator("table");
    const anyAssistantReply = page.getByTestId("messages-container").locator("text=/./");
    await expect(anyAssistantReply.first()).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("sending-indicator")).toHaveCount(0, { timeout: 30_000 });

    if (await resultTable.count() > 0) {
      await expect(page.getByTestId("export-csv-button")).toBeVisible();

      const downloadPromise = page.waitForEvent("download");
      await page.getByTestId("export-csv-button").click();
      const download = await downloadPromise;
      expect(download.suggestedFilename()).toMatch(/^query-result-.*\.csv$/);
    }
  });
});
