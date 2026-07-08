export function uniqueEmail(prefix) {
  return `${prefix}_${Date.now()}_${Math.floor(Math.random() * 1e6)}@e2e-test.com`;
}

/** Fills and submits the signup form. Assumes we're on the login screen. */
export async function signupViaUi(page, { name, email, password }) {
  await page.getByTestId("switch-to-signup").click();
  await page.getByTestId("signup-name-input").fill(name);
  await page.getByTestId("email-input").fill(email);
  await page.getByTestId("password-input").fill(password);
  await page.getByTestId("auth-submit").click();
}

export async function loginViaUi(page, { email, password }) {
  await page.getByTestId("email-input").fill(email);
  await page.getByTestId("password-input").fill(password);
  await page.getByTestId("auth-submit").click();
}
