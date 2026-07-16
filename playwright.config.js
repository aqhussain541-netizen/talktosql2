import { defineConfig } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const backendDir = path.join(__dirname, "backend");
const pythonExecutable = process.platform === "win32"
  ? path.join(backendDir, "venv", "Scripts", "python.exe")
  : fs.existsSync(path.join(backendDir, "venv", "bin", "python"))
    ? path.join(backendDir, "venv", "bin", "python")
    : "python3";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false, // tests share one backend DB/app instance — avoid cross-test interference
  workers: 1,
  retries: 0,
  timeout: 30_000,
  use: {
    baseURL: "http://localhost:5173",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      // Fresh, isolated app DB per e2e run (backend/e2e_test.db) — never touches
      // the real backend/app_data.db. python-dotenv's load_dotenv() (called in
      // config.py) does NOT override already-set OS env vars, so this APP_DB_URL
      // wins over whatever backend/.env has, while GROQ_API_KEY/ENCRYPTION_KEY
      // etc. still load normally from backend/.env.
      command: `"${pythonExecutable}" -m uvicorn app.main:app --port 8000`,
      cwd: backendDir,
      env: {
        APP_DB_URL: "sqlite:///./e2e_test.db",
        ENV: "development",
        // The e2e suite signs up/logs in many times in quick succession from
        // the same IP (127.0.0.1) — that's exactly what the login/signup
        // brute-force rate limiter is designed to block (see
        // backend/tests/test_auth_security.py for the dedicated regression
        // test of that behavior). Relaxed here so functional e2e flows don't
        // spuriously trip it; NOT relaxed in production.
        LOGIN_RATE_LIMIT_PER_MINUTE: "1000",
        LOGIN_RATE_LIMIT_PER_HOUR: "5000",
      },
      url: "http://localhost:8000/health",
      reuseExistingServer: false,
      timeout: 30_000,
    },
    {
      command: "npm run dev -- --port 5173 --strictPort",
      cwd: __dirname,
      url: "http://localhost:5173",
      reuseExistingServer: false,
      timeout: 30_000,
    },
  ],
});
