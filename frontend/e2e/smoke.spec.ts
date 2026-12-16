import { expect, test, type Page } from "@playwright/test";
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

test("approve paid chapters and download the audiobook ZIP", ({ page }) =>
  smoke(page, false));

test("recover a paid job after a lost response and reload", ({ page }) =>
  smoke(page, true));

async function smoke(page: Page, dropResponse: boolean) {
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
    if (msg.type() !== "error") return;
    if (
      dropResponse &&
      msg.location().url.endsWith("/api/jobs") &&
      msg.text().includes("net::ERR_FAILED")
    ) return;
    errors.push(msg.text());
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
    let submit = create;
    let posts = 0;
    let original = "";
    let inspection = "";
    if (dropResponse) {
      // Let the real server commit the POST, then drop only the browser response.
      await page.route("**/api/jobs", async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        posts++;
        inspection = route.request().postDataJSON().inspection_id;
        const accepted = await route.fetch();
        expect(accepted.status()).toBe(202);
        original = (await accepted.json()).job_id;
        await route.abort("failed");
      });
      await create.click();
      submit = page.getByRole("button", { name: "Open original job" });
      await expect(submit).toBeVisible({ timeout: 15_000 });
      const [fresh] = await Promise.all([
        page.waitForResponse(/\/inspect$/),
        page.reload(),
      ]);
      expect((await fresh.json()).inspection_id).not.toBe(inspection);
      await expect(submit).toBeVisible();
      await expect(create).toHaveCount(0);
    }
    const [stream] = await Promise.all([
      page.waitForResponse(/\/api\/jobs\/[^/]+\/events\?/, { timeout: 15_000 }),
      submit.click(),
    ]);
    await expect(page).toHaveURL(/\/jobs\/[^/]+$/);
    if (dropResponse) {
      expect(new URL(page.url()).pathname).toBe("/jobs/" + original);
      expect(posts).toBe(1);
      const jobs = await page.request.get(new URL("/api/jobs", url).href);
      expect(await jobs.json()).toMatchObject([{ job_id: original }]);
    }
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
}
