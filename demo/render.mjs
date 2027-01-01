// Draws demo/stage.html. Several browsers each draw a part of the film.
//   node demo/render.mjs --out demo/out                 the film, without sound
//   node demo/render.mjs --out demo/out --stills 3,10.5 single pictures
import { spawn } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { availableParallelism } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const FPS = 30;
const arg = (name) => { const i = process.argv.indexOf("--" + name); return i < 0 ? undefined : process.argv[i + 1]; };
const out = arg("out");
const timeline = JSON.parse(readFileSync(join(out, "timeline.json"), "utf8"));
const facts = JSON.parse(readFileSync(join(out, "facts.json"), "utf8"));

async function stage(browser) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  page.on("pageerror", (error) => { throw error; });
  await page.goto(pathToFileURL(fileURLToPath(new URL("stage.html", import.meta.url))).href);
  await page.evaluate(([t, f]) => window.prepare(t, f), [timeline, facts]);
  return page;
}

const browser = await chromium.launch({ channel: arg("channel") });
if (arg("stills")) {
  const page = await stage(browser);
  for (const t of arg("stills").split(",").map(Number)) {
    await page.evaluate((x) => window.seek(x), t);
    await page.screenshot({ path: join(out, `still-${t.toFixed(1).padStart(5, "0")}.png`) });
  }
} else {
  const frames = Math.ceil(timeline.seconds * FPS), parts = Math.min(4, availableParallelism());
  const size = Math.ceil(frames / parts);
  await Promise.all([...Array(parts).keys()].map(async (part) => {
    const page = await stage(await chromium.launch());
    const ffmpeg = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "mjpeg",
      "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", join(out, `part-${part}.mp4`)],
    { stdio: ["pipe", "inherit", "inherit"] });
    const done = new Promise((ok, no) => ffmpeg.on("close", (code) => (code ? no(new Error("ffmpeg failed")) : ok())));
    for (let i = part * size; i < Math.min(frames, (part + 1) * size); i++) {
      await page.evaluate((x) => window.seek(x), i / FPS);
      const picture = await page.screenshot({ type: "jpeg", quality: 96 });
      if (!ffmpeg.stdin.write(picture)) await new Promise((ok) => ffmpeg.stdin.once("drain", ok));
    }
    ffmpeg.stdin.end();
    await done;
    await page.context().browser().close();
  }));
  writeFileSync(join(out, "parts.txt"), [...Array(parts).keys()].map((p) => `file part-${p}.mp4\n`).join(""));
}
await browser.close();
