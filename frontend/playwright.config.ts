import { defineConfig } from "@playwright/test";
import path from "node:path";
import os from "node:os";

const root = path.resolve(__dirname, "..");
const isolatedData = path.join(os.tmpdir(), `qiwen-browser-${process.pid}-${Date.now()}`);
export default defineConfig({
  testDir: "./e2e",
  outputDir: "../.data/browser-results",
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 30_000 },
  reporter: "list",
  use: { baseURL: "http://127.0.0.1:28112", headless: true, screenshot: "only-on-failure", trace: "off" },
  webServer: [
    {
      command: `"${path.join(root, ".venv", "Scripts", "python.exe")}" -m uvicorn app.main:app --host 127.0.0.1 --port 28111`,
      url: "http://127.0.0.1:28111/api/health", timeout: 120_000, reuseExistingServer: false,
      env: { PYTHONPATH: path.join(root, "backend"), QIWEN_DATA_DIR: isolatedData,
        QIWEN_MODEL_MODE: "mock", QIWEN_RAG_MODE: "bm25", QIWEN_RAG_RERANK_MODE: "none", HF_HUB_OFFLINE: "1",
        QIWEN_SUMMARY_ENABLED: "false", QIWEN_RAG_WARMUP: "false" },
    },
    {
      command: "npm run dev -- --hostname 127.0.0.1 --port 28112",
      url: "http://127.0.0.1:28112/login", timeout: 120_000, reuseExistingServer: false,
      env: { BACKEND_URL: "http://127.0.0.1:28111", NEXT_PUBLIC_API_URL: "" },
    },
  ],
});
