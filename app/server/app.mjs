import fs from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import { randomBytes, timingSafeEqual } from "node:crypto";
import { config as defaultConfig } from "./config.mjs";
import {
  calibrate, doctor, downloadStatus, install, installGit, probe, repair, repairAfterUpdate, retrieval, setRetrieval, setupInfo, startDownload
} from "./setup.mjs";
import {
  archiveIntegrity, createProject, deleteSession, excludeDirectory, includeDirectory, insights, MemoryError, moveSession, overview, readFile,
  readSession, removeProject, rollbackPreview, rollbackProject, saveFiles, search, syncSessions, systemStatus, updateProject
} from "./memory.mjs";

const mimeTypes = new Map([
  [".html", "text/html; charset=utf-8"],
  [".js", "text/javascript; charset=utf-8"],
  [".css", "text/css; charset=utf-8"],
  [".svg", "image/svg+xml"],
  [".ico", "image/x-icon"],
  [".json", "application/json; charset=utf-8"]
]);

function json(response, status, payload) {
  response.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
  response.end(JSON.stringify(payload));
}

async function readJson(request, maxBytes) {
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > maxBytes) throw new Error("请求内容超过上限");
    chunks.push(chunk);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    throw new Error("请求格式无效");
  }
}

async function serveStatic(response, staticRoot, pathname) {
  const requested = pathname === "/" ? "index.html" : pathname.slice(1);
  let target = path.resolve(staticRoot, requested);
  if (!target.startsWith(`${path.resolve(staticRoot)}${path.sep}`) && target !== path.join(path.resolve(staticRoot), "index.html")) {
    json(response, 404, { error: "页面不存在" });
    return;
  }
  try {
    const stats = await fs.stat(target);
    if (!stats.isFile()) throw new Error();
  } catch {
    target = path.join(staticRoot, "index.html");
  }
  try {
    const content = await fs.readFile(target);
    response.writeHead(200, { "content-type": mimeTypes.get(path.extname(target)) ?? "application/octet-stream" });
    response.end(content);
  } catch {
    json(response, 404, { error: "前端文件尚未构建" });
  }
}

export async function startMemoryOrchestratorServer(serviceConfig = defaultConfig) {
  const token = serviceConfig.apiToken || randomBytes(32).toString("hex");
  const credential = Buffer.from(token);
  // An updated app brings a newer Runtime; the hooks keep running the old one until it is copied over.  The page
  // reads the install state only after this finished, and hears if it failed.
  const updated = repairAfterUpdate(serviceConfig).catch((reason) => ({ error: reason instanceof Error ? reason.message : String(reason) }));
  // Writes run one at a time so two quick saves cannot interleave their file checks and commits.
  let pendingWrite = Promise.resolve();
  const write = (operation) => async (request) => {
    const body = await readJson(request, serviceConfig.maxBodyBytes);
    const result = pendingWrite.then(() => operation(serviceConfig, body));
    pendingWrite = result.catch(() => {});
    return result;
  };
  const routes = new Map([
    ["GET /api/overview", () => overview(serviceConfig)],
    ["GET /api/file", (_request, url) => readFile(serviceConfig, url.searchParams.get("path") ?? "")],
    ["PUT /api/files", write((config, body) => saveFiles(config, body.files))],
    ["POST /api/projects", write(createProject)],
    ["PUT /api/projects", write(updateProject)],
    ["DELETE /api/projects", write(removeProject)],
    ["POST /api/excluded", write(excludeDirectory)],
    ["DELETE /api/excluded", write(includeDirectory)],
    ["GET /api/session", (_request, url) => readSession(serviceConfig, url.searchParams.get("session"))],
    ["DELETE /api/sessions", write(deleteSession)],
    ["POST /api/sessions/move", write(moveSession)],
    ["POST /api/sync", () => syncSessions(serviceConfig)],
    ["GET /api/rollback", (_request, url) => rollbackPreview(serviceConfig, url.searchParams.get("project") ?? "")],
    ["POST /api/rollback", write(rollbackProject)],
    ["GET /api/search", (_request, url) => search(serviceConfig, url.searchParams.get("q") ?? "", {
      host: url.searchParams.get("host"), skill: url.searchParams.get("skill"), file: url.searchParams.get("file"),
      model: url.searchParams.get("model"), nested: url.searchParams.get("nested") === "true"
    })],
    ["GET /api/insights", (_request, url) => insights(serviceConfig, url.searchParams.get("days"), url.searchParams.get("project"))],
    ["GET /api/system", () => systemStatus(serviceConfig)],
    ["GET /api/archive-integrity", () => archiveIntegrity(serviceConfig)],
    ["POST /api/doctor", () => doctor(serviceConfig)],
    ["GET /api/setup", async () => ({ ...await setupInfo(serviceConfig), repair_error: (await updated)?.error ?? "" })],
    ["POST /api/setup", write(install)],
    ["POST /api/repair", write((config, body) => repair(config, body.hosts))],
    ["POST /api/git", () => installGit()],
    ["GET /api/retrieval", () => retrieval(serviceConfig)],
    ["PUT /api/retrieval", write(setRetrieval)],
    ["POST /api/retrieval/calibrate", () => calibrate(serviceConfig)],
    ["POST /api/models/probe", () => probe(serviceConfig)],
    ["POST /api/models/download", write(startDownload)],
    ["GET /api/models/download", () => downloadStatus()]
  ]);
  const server = http.createServer(async (request, response) => {
    try {
      const url = new URL(request.url ?? "/", `http://${serviceConfig.host}`);
      if (url.pathname.startsWith("/api/")) {
        const supplied = Buffer.from(String(request.headers["x-memory-access"] ?? ""));
        if (supplied.length !== credential.length || !timingSafeEqual(supplied, credential)) {
          json(response, 403, { error: "无法验证此窗口，请从记忆统筹重新打开" });
          return;
        }
      }
      const route = routes.get(`${request.method} ${url.pathname}`);
      if (route) {
        json(response, 200, await route(request, url));
        return;
      }
      if (url.pathname.startsWith("/api/")) {
        json(response, 404, { error: "接口不存在" });
        return;
      }
      await serveStatic(response, serviceConfig.staticRoot, url.pathname);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      json(response, reason instanceof MemoryError ? reason.status : 500, { error: message });
    }
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(serviceConfig.port, serviceConfig.host, resolve);
  });
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : serviceConfig.port;
  return {
    url: `http://${serviceConfig.host}:${port}`,
    token,
    updated,
    stop: () => new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()))
  };
}
