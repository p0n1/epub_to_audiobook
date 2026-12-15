import { expect, test } from "@playwright/test";
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm, unlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

function interpreter() {
  if (process.env.PYTHON) return process.env.PYTHON;
  const local = resolve("../venv/bin/python");
  if (existsSync(local)) return local;
  return spawnSync("python3", ["--version"]).status === 0 ? "python3" : "python";
}

// Use the existing Python runtime to read each ZIP member and verify its CRC.
const inspectZip = `
import json, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    for entry in archive.infolist():
        data = archive.read(entry)
        if data[:4] != b"RIFF" or data[8:12] != b"WAVE" or len(data) <= 44:
            raise ValueError(f"Invalid WAV: {entry.filename}")
    print(json.dumps(sorted(archive.namelist())))
`;

test("approve paid chapters and download the audiobook ZIP", async ({ page }) => {
  const python = interpreter();
  const root = await mkdtemp(join(tmpdir(), "eta-smoke-"));
  const server = spawn(python, ["-m", "tests.e2e_server", root], {
    cwd: "..",
    stdio: ["ignore", "pipe", "inherit"],
  });
  const closed = new Promise<void>((done) => server.once("close", () => done()));
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });

  try {
    const lines = createInterface({ input: server.stdout });
    const url = await new Promise<string>((ready, reject) => {
      server.once("error", reject);
      lines.on("line", (line) => {
        if (line.startsWith("http://127.0.0.1:")) ready(line);
      });
      lines.once("close", () => reject(new Error("Server exited before startup")));
    });
    await page.goto(url);
    await page.locator('input[type="file"]').setInputFiles(join(root, "sample.epub"));
    await expect(page.locator(".chapter summary")).toHaveText(
      ["Chapter 1", "Chapter 2", "Chapter 3"],
      { timeout: 15_000 },
    );

    const [quote] = await Promise.all([
      page.waitForResponse(/\/quote$/),
      page.getByRole("checkbox", { name: "2", exact: true }).uncheck(),
    ]);
    expect(quote.ok()).toBeTruthy();
    await expect(page.getByText("2 selected")).toBeVisible();
    await expect(page.getByText("$0.05")).toBeVisible();

    const create = page.getByRole("button", { name: "Create audiobook" });
    await expect(create).toBeDisabled();
    await page.getByRole("checkbox", { name: "I accept the potential charges" }).check();
    const [stream] = await Promise.all([
      page.waitForResponse(/\/api\/jobs\/[^/]+\/events\?/, { timeout: 15_000 }),
      create.click(),
    ]);
    await expect(page).toHaveURL(/\/jobs\/[^/]+$/);
    expect(stream.headers()["content-type"]).toContain("text/event-stream");
    await unlink(join(root, ".eta_server", "hold"));
    await expect(page.locator(".badge.succeeded")).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("audio")).toBeVisible();
    const files = ["0001_Chapter_1.wav", "0003_Chapter_3.wav"];
    await expect(page.locator(".artifact-audio span")).toHaveText(files);

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("link", { name: "Download all audio (ZIP)" }).click(),
    ]);
    expect(download.suggestedFilename()).toMatch(/\.zip$/);
    const contents = execFileSync(python, ["-c", inspectZip, await download.path()], {
      encoding: "utf8",
    });
    expect(JSON.parse(contents)).toEqual(files);
    expect(errors).toEqual([]);
  } finally {
    await rm(join(root, ".eta_server", "hold"), { force: true });
    await page.close().catch(() => {});
    server.kill("SIGTERM");
    const timeout = new Promise<void>((resolve) => {
      setTimeout(resolve, 5_000).unref();
    });
    await Promise.race([closed, timeout]);
    if (server.exitCode === null && server.signalCode === null) {
      server.kill("SIGKILL");
    }
    await closed;
    await rm(root, { recursive: true, force: true });
  }
});
