import { expect, test, type Page } from "@playwright/test";
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm, unlink, writeFile } from "node:fs/promises";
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
  smoke(page, "zip"));

test("recover a paid job after a lost response and reload", ({ page }) =>
  smoke(page, "reload"));

test("retry only failed synthesis and download the complete M4B", ({ page }) =>
  smoke(page, "partial"));

test("cancel during chapter 2 and resume with chapter 1 intact", ({ page }) =>
  smoke(page, "cancelled"));

test("match a Chinese EPUB automatically and refresh the quote after an override", ({ page }) =>
  smoke(page, "language"));

async function smoke(page: Page, scenario: "zip" | "reload" | "partial" | "cancelled" | "language") {
  const dropResponse = scenario === "reload";
  const recovery = scenario === "partial" || scenario === "cancelled";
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
    if (scenario === "language") {
      await page.getByRole("group", { name: "Voice provider" })
        .getByRole("button", { name: /\bEdge$/ }).click();
      const language = page.getByLabel("Narration language", { exact: true });
      const voice = page.getByLabel("Voice name", { exact: true });
      await expect(voice).toHaveValue("en-US-GuyNeural");
      const [matched] = await Promise.all([
        page.waitForResponse((r) =>
          r.url().endsWith("/inspect") && r.request().postDataJSON().tts.options.language === "zh-TW",
        ),
        page.locator('input[type="file"][accept*=".epub"]').setInputFiles(
          resolve("../tests/quality/corpus/zh_daodejing_pg7337.epub"),
        ),
      ]);
      expect(matched.ok()).toBeTruthy();
      expect(matched.request().postDataJSON().tts.options.voice_name).toBe("zh-TW-HsiaoChenNeural");
      await expect(page.getByText("Book language · zh-Hant · Estimated from text")).toBeVisible();
      await expect(page.getByText(/Automatically selected zh-TW/)).toBeVisible();
      await expect(language).toHaveValue("zh-TW");
      await expect(voice).toHaveValue("zh-TW-HsiaoChenNeural");
      const consent = page.getByRole("checkbox", { name: "I accept the potential charges" });
      await expect(consent).not.toBeChecked();
      await consent.check();
      const create = page.getByRole("button", { name: "Create audiobook" });
      await expect(create).toBeEnabled();
      await page.getByRole("button", { name: "Switch narration to en-US" }).click();
      await expect(language).toHaveValue("en-US");
      await expect(voice).toHaveValue("en-US-GuyNeural");
      await expect(consent).not.toBeChecked();
      await expect(create).toBeDisabled();
      await consent.check();
      const [response] = await Promise.all([
        page.waitForResponse(/\/inspect$/),
        page.getByRole("button", { name: "Switch narration to zh-TW" }).click(),
      ]);
      expect(response.request().postDataJSON().tts.options.language).toBe("zh-TW");
      await expect(language).toHaveValue("zh-TW");
      await expect(voice).toHaveValue("zh-TW-HsiaoChenNeural");
      await expect(consent).not.toBeChecked();
      await expect(create).toBeDisabled();
      await expect(page.getByText("Switch narration to zh-TW")).toHaveCount(0);
      expect(await (await page.request.get(new URL("/api/jobs", url).href)).json()).toEqual([]);
      expect(errors).toEqual([]);
      return;
    }
    const [inspect] = await Promise.all([
      page.waitForResponse(/\/inspect$/),
      page.locator('input[type="file"][accept*=".epub"]').setInputFiles(join(root, "sample.epub")),
    ]);
    const { total_chars: totalChars } = await inspect.json();
    await expect(page.locator(".chapter summary")).toHaveText(
      ["Chapter 1", "Chapter 2", "Chapter 3"],
      { timeout: 15_000 },
    );

    const data = join(root, ".eta_server");
    if (recovery) {
      await writeFile(join(data, scenario === "partial" ? "fail2" : "block2"), "");
      if (scenario === "partial") {
        await page.getByText("Output settings", { exact: true }).click();
        await page.getByRole("checkbox", { name: "Create M4B" }).check();
      }
      await expect(page.getByText("3 selected · 0 skipped")).toBeVisible();
    } else {
      const [quote] = await Promise.all([
        page.waitForResponse(/\/quote$/),
        page.getByRole("checkbox", { name: "2", exact: true }).uncheck(),
      ]);
      expect(quote.ok()).toBeTruthy();
      await expect(page.getByText("2 selected")).toBeVisible();
    }
    const create = page.getByRole("button", { name: "Create audiobook" });
    // Fake charges one cent per character across three equal-length chapters.
    const chars = recovery ? totalChars : totalChars / 3 * 2;
    await expect(page.locator("form .badge.estimated")).toHaveText(`estimated · $${chars * 0.01}`);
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
    await unlink(join(data, "hold"));
    if (recovery) {
      await retryBook(page, data, scenario, totalChars);
      expect(errors).toEqual([]);
      return;
    }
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
    await rm(root, { recursive: true, force: true, maxRetries: 5 });
  }
}

async function retryBook(page: Page, data: string, status: "partial" | "cancelled", totalChars: number) {
  const timeout = 15_000;
  const calls = async () => (await readFile(join(data, "calls"), "utf8")).trim().split(/\s+/);
  const files = ["0001_Chapter_1.wav", "0002_Chapter_2.wav", "0003_Chapter_3.wav"];
  const audio = page.locator(".artifact-audio span");
  const cancelled = status === "cancelled";
  if (cancelled) {
    await expect.poll(() => existsSync(join(data, "blocked2")), { timeout }).toBe(true);
    await page.getByRole("button", { name: /^cancel$/i }).click();
  }
  await expect(page.locator(".summary .badge." + status)).toBeVisible({ timeout });
  expect(await calls()).toEqual(cancelled ? ["1", "2"] : ["1", "2", "3"]);
  await expect(audio).toHaveText(cancelled ? [files[0]] : [files[0], files[2]]);
  const states = page.locator("section").filter({
    has: page.getByRole("heading", { name: "Chapters", exact: true }),
  }).locator(".badge");
  await expect(states).toHaveText(cancelled
    ? ["completed", "cancelled", "cancelled"]
    : ["completed", "failed", "completed"]);
  if (!cancelled) {
    const failure = page.getByRole("alert");
    await expect(failure).toContainText("Speech synthesis · Chapter 2");
    await expect(failure).toContainText("The cause is unknown");
    await expect(page.getByText(/Retry keeps the same settings/)).toBeVisible();
    await expect(page.getByText(/Reuse settings to/)).toBeVisible();
    await expect(page.getByRole("log")).toContainText("synthesis_failed");
    await expect(page.locator("body")).not.toContainText("sk-CANARY");
    await unlink(join(data, "fail2"));
  }

  const [response] = await Promise.all([
    page.waitForResponse(/\/retry\/quote$/),
    page.getByRole("button", { name: /^retry$/i }).click(),
  ]);
  const quote = await response.json();
  const billable = cancelled ? 2 : 1;
  expect(quote).toMatchObject({
    selected_count: 3,
    skipped_count: 3 - billable,
    billable_count: billable,
    total_chars: totalChars,
    billable_chars: totalChars / 3 * billable,
  });
  expect(quote.billable_chars).toBeGreaterThan(0);
  const amount = quote.billable_chars * 0.01;
  expect(quote.cost_estimate).toMatchObject({ kind: "estimated", amount });
  expect(quote.quote_fingerprint).toMatch(/\S/);
  const panel = page.locator(".panel").filter({
    has: page.getByRole("heading", { name: "Retry chapters", exact: true }),
  });
  await expect(panel.locator(".badge.estimated")).toHaveText(`estimated · $${amount}`);
  await expect(panel.getByText(billable + " billable chapter")).toBeVisible();
  const start = panel.getByRole("button", { name: "Start retry" });
  const consent = panel.getByRole("checkbox", { name: "I accept the potential charges" });
  await expect(start).toBeDisabled();
  await expect(consent).not.toBeChecked();
  await consent.check();
  const [retry] = await Promise.all([
    page.waitForResponse(/\/retry$/),
    start.click(),
  ]);
  expect(retry.request().method()).toBe("POST");
  expect(retry.request().postDataJSON()).toMatchObject({
    quote_fingerprint: quote.quote_fingerprint,
    acknowledge_cost: true,
  });
  expect(retry.status()).toBe(202);
  await expect(page).toHaveURL(new URL("/jobs/" + (await retry.json()).job_id, page.url()).href);
  await expect(page.locator(".summary .badge.succeeded").filter({ hasText: /^succeeded$/ })).toBeVisible({ timeout });
  await expect(page.getByText("Book ready", { exact: true })).toBeVisible();
  await expect(states).toHaveText(cancelled
    ? ["skipped", "completed", "completed"]
    : ["skipped", "completed", "skipped"]);
  expect(await calls()).toEqual(cancelled ? ["1", "2", "2", "3"] : ["1", "2", "3", "2"]);
  await expect(audio).toHaveText(files);
  if (!cancelled) await checkM4b(page);
}

async function checkM4b(page: Page) {
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator(".artifact-m4b").getByRole("link").click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/\.m4b$/i);
  const path = await download.path();
  const probe = JSON.parse(execFileSync("ffprobe", [
    "-v", "error", "-select_streams", "a", "-show_streams", "-show_chapters",
    "-show_format", "-of", "json", path,
  ], { encoding: "utf8" }));
  expect(probe.streams).toMatchObject([{ codec_name: "aac" }]);
  expect(probe.chapters).toHaveLength(3);
  // Fake emits 3,200 frames at 16 kHz for each chapter.
  for (const [i, chapter] of probe.chapters.entries()) {
    expect(chapter.tags.title).toBe("Chapter " + (i + 1));
    expect(Number(chapter.start_time)).toBeCloseTo(i * 0.2, 2);
    expect(Number(chapter.end_time)).toBeCloseTo((i + 1) * 0.2, 2);
  }
  expect(Number(probe.format.duration)).toBeCloseTo(0.6, 1);
  execFileSync("ffmpeg", ["-v", "error", "-xerror", "-i", path, "-map", "0:a:0", "-f", "null", "-"]);
}
