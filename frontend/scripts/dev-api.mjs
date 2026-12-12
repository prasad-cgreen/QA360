// Starts the FastAPI backend for local development (used by `npm run dev`).
// Uses the backend's own virtualenv; works on Windows and Linux/macOS.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const backend = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "backend");
const python = process.platform === "win32"
  ? join(backend, ".venv", "Scripts", "python.exe")
  : join(backend, ".venv", "bin", "python");

if (!existsSync(python)) {
  console.error(`Backend virtualenv not found at ${python}`);
  console.error("Create it first:  cd backend && python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt");
  process.exit(1);
}

const port = process.env.API_PORT ?? "8000";
const child = spawn(
  python,
  ["-m", "uvicorn", "app.main:app_factory", "--factory", "--reload", "--host", "127.0.0.1", "--port", port],
  { cwd: backend, stdio: "inherit" },
);
child.on("exit", (code) => process.exit(code ?? 0));
for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => child.kill(sig));
