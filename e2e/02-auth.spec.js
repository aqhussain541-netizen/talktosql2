import { test, expect } from "@playwright/test";
import { uniqueEmail, signupViaUi, loginViaUi } from "./helpers.js";

test.describe("authentication", () => {
  test("signup, logout, and login again with the same credentials", async ({ page }) => {
    await page.goto("/");
    // SSO is unconfigured in this e2e run (no OIDC_* env set) — the button
    // must not render at all in that case, not just be disabled.
    await expect(page.getByTestId("sso-login-button")).toHaveCount(0);

    const email = uniqueEmail("auth");
    const password = "userpass123";

    await signupViaUi(page, { name: "E2E User", email, password });
    await expect(page.getByTestId("user-menu-trigger")).toBeVisible({ timeout: 10_000 });
    // Not the bootstrap admin (01-query.spec.js already claimed that slot).
    await expect(page.getByTestId("user-group-badge")).toHaveText("user");
    await expect(page.getByTestId("nav-admin")).toHaveCount(0);

    await page.getByTestId("user-menu-trigger").click();
    await page.getByTestId("logout-button").click();
    await expect(page.getByTestId("auth-submit")).toBeVisible();

    await loginViaUi(page, { email, password });
    await expect(page.getByTestId("user-menu-trigger")).toBeVisible({ timeout: 10_000 });
  });

  test("login with wrong password shows an error and does not authenticate", async ({ page }) => {
    await page.goto("/");
    const email = uniqueEmail("wrongpass");
    await signupViaUi(page, { name: "Wrong Pass User", email, password: "correctpass123" });
    await page.getByTestId("user-menu-trigger").click();
    await page.getByTestId("logout-button").click();

    await loginViaUi(page, { email, password: "totally-wrong-password" });
    await expect(page.getByTestId("login-error")).toBeVisible();
    await expect(page.getByTestId("user-menu-trigger")).toHaveCount(0);
  });

  test("duplicate signup email is rejected with an error", async ({ page }) => {
    await page.goto("/");
    const email = uniqueEmail("dup");
    await signupViaUi(page, { name: "First", email, password: "pass12345" });
    await page.getByTestId("user-menu-trigger").click();
    await page.getByTestId("logout-button").click();

    await page.getByTestId("switch-to-signup").click();
    await page.getByTestId("signup-name-input").fill("Second");
    await page.getByTestId("email-input").fill(email);
    await page.getByTestId("password-input").fill("pass12345");
    await page.getByTestId("auth-submit").click();
    await expect(page.getByTestId("login-error")).toBeVisible();
  });
});
