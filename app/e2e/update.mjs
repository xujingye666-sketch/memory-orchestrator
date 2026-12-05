// An installed app updates itself: it hears of a newer build, downloads and installs it on one click, restarts into
// it, and the new version repairs the installation.  The newer build is served from this machine, so nothing is
// published.  Run after e2e/wizard.mjs, on the same throwaway CI machine.
// Usage: node e2e/update.mjs <installed 记忆统筹.exe> <directory holding the newer build's latest.yml and installer>
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { chromium } from "playwright-core";

const [executable, feedArgument] = process.argv.slice(2);
if (!executable || !feedArgument) throw new Error("usage: node e2e/update.mjs <installed exe> <feed dir>");
const feed = path.resolve(feedArgument);
if (!process.env.CI) throw new Error("run this only on a throwaway CI machine");
const next = /^version: (.+)$/m.exec(fs.readFileSync(path.join(feed, "latest.yml"), "utf8"))[1].trim();

const server = http.createServer((request, response) => {
  const file = path.join(feed, decodeURIComponent(new URL(request.url, "http://localhost").pathname));
  console.log(`feed: ${request.method} ${request.url}`);
  if (!file.startsWith(feed + path.sep) || !fs.existsSync(file)) return void response.writeHead(404).end();
  response.writeHead(200, { "content-length": fs.statSync(file).size });
  fs.createReadStream(file).pipe(response);
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
// Point the installed app at that feed instead of GitHub; nothing else of the installation changes.
fs.writeFileSync(path.join(path.dirname(executable), "resources", "app-update.yml"),
  `provider: generic\nurl: http://127.0.0.1:${server.address().port}/\nupdaterCacheDirName: memory-orchestrator-updater\n`);

const port = 9334;
let browser;
// electron-updater logs to the console; shown if the update never arrives.
const app = spawn(executable, [`--remote-debugging-port=${port}`, "--enable-logging"]);
let output = "";
for (const stream of [app.stdout, app.stderr]) stream.on("data", (chunk) => { output += chunk; });
for (let tries = 0; !browser; tries++) {
  browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`).catch((reason) => {
    if (tries > 120 || app.exitCode !== null) throw reason;
    return new Promise((resolve) => setTimeout(resolve, 1000));
  });
}
const page = await (async () => {
  for (let tries = 0; tries < 120; tries++) {
    const found = browser.contexts().flatMap((context) => context.pages()).find((candidate) => candidate.url().startsWith("http://127.0.0.1"));
    if (found) return found;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error("the app opened no window");
})();

const banner = page.locator(".update-banner", { hasText: next });
await banner.waitFor({ timeout: 120_000 }).catch((reason) => {
  console.error(`the app did not offer ${next}; its output:\n${output}`);
  throw reason;
});
console.log(await banner.innerText());
await banner.getByRole("button", { name: "升级并重启" }).click();
await browser.close().catch(() => {});

// The new version records itself once its repair succeeded.
const settings = path.join(process.env.APPDATA, "memory-orchestrator", "settings.json");
for (let waited = 0; ; waited += 5) {
  const saved = fs.existsSync(settings) ? JSON.parse(fs.readFileSync(settings, "utf8")) : {};
  if (saved.appVersion === next) break;
  if (waited > 600) throw new Error(`the app did not come back as ${next}; settings say ${saved.appVersion}`);
  await new Promise((resolve) => setTimeout(resolve, 5000));
}
console.log(`updated to ${next} and repaired`);
spawnSync("taskkill", ["/IM", path.basename(executable), "/T", "/F"]);
server.close();
