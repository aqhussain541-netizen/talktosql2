import { test, expect } from "@playwright/test";
import { uniqueEmail, signupViaUi } from "./helpers.js";

// This app's multi-tenancy model: one deployment serves many USERS with
// per-user chat history isolation and role-driven data access (not separate
// company tenants sharing a deployment — see backend IDOR tests for the
// server-side guarantee). These tests verify that isolation holds through
// the actual UI, not just the API.
test.describe("multi-tenant data isolation", () => {
  test("two regular users each only see their own chat sessions", async ({ browser }) => {
    const contextA = await browser.newContext();
    const contextB = await browser.newContext();
    const pageA = await contextA.newPage();
    const pageB = await contextB.newPage();

    const emailA = uniqueEmail("tenant_a");
    const emailB = uniqueEmail("tenant_b");

    await pageA.goto("/");
    await signupViaUi(pageA, { name: "Tenant A", email: emailA, password: "pass12345" });
    await expect(pageA.getByTestId("user-menu-trigger")).toBeVisible({ timeout: 10_000 });
    // Neither is the bootstrap admin (01-query.spec.js already claimed that slot).
    await expect(pageA.getByTestId("nav-admin")).toHaveCount(0);

    await pageB.goto("/");
    await signupViaUi(pageB, { name: "Tenant B", email: emailB, password: "pass12345" });
    await expect(pageB.getByTestId("user-menu-trigger")).toBeVisible({ timeout: 10_000 });
    await expect(pageB.getByTestId("nav-admin")).toHaveCount(0);

    // If a connection exists (01-query.spec.js creates one), the chat input is
    // enabled and both users share it — a chat sent by A must never surface in
    // B's session list even though they're querying the exact same connection.
    if (await pageA.getByTestId("chat-input").isEnabled()) {
      await pageA.getByTestId("chat-input").fill("tenant A private question marker xyz123");
      await pageA.getByTestId("send-button").click();
      await pageA.waitForTimeout(1500); // let the session title update from the question text

      await pageB.reload();
      await expect(pageB.getByText("xyz123")).toHaveCount(0);
    }

    await contextA.close();
    await contextB.close();
  });
});
