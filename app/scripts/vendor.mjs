// Fetch the programs the installer carries into <repo>/vendor: the embeddable Python that runs the Runtime and the
// llama.cpp server that runs the local models.  Each download is pinned by version and SHA-256.
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const repo = path.resolve(import.meta.dirname, "..", "..");
const vendor = path.join(repo, "vendor");

const packages = [
  {
    name: "python",
    url: "https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip",
    sha256: "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
  },
  {
    name: "llama",
    url: "https://github.com/ggml-org/llama.cpp/releases/download/b13006/llama-b13006-bin-win-vulkan-x64.zip",
    sha256: "ac57ca1cc89fa752e81e330d09afc13130443a642bda3775b5797255a7cfd3ec",
    // Only the server and what it loads: the other tools double the size.
    keep: (file) => /^(llama-server(-impl)?\.(exe|dll)|llama\.dll|llama-common\.dll|mtmd\.dll|libomp\.dll|LICENSE.*|ggml(?!-rpc).*\.dll)$/.test(file)
  }
];

for (const item of packages) {
  const target = path.join(vendor, item.name);
  const stamp = path.join(target, ".sha256");
  if (existsSync(stamp)) continue;
  console.log(`下载 ${item.url}`);
  const response = await fetch(item.url);
  if (!response.ok) throw new Error(`${item.url}: HTTP ${response.status}`);
  const data = Buffer.from(await response.arrayBuffer());
  const digest = createHash("sha256").update(data).digest("hex");
  if (digest !== item.sha256) throw new Error(`${item.url} 校验不符：${digest}`);
  const scratch = mkdtempSync(path.join(tmpdir(), "memory-vendor-"));
  try {
    const archive = path.join(scratch, "package.zip");
    writeFileSync(archive, data);
    const unpacked = path.join(scratch, "files");
    mkdirSync(unpacked);
    // Windows' own tar reads zip archives; Git's GNU tar on the PATH does not.
    execFileSync(path.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "tar.exe"), ["-xf", archive, "-C", unpacked]);
    rmSync(target, { recursive: true, force: true });
    mkdirSync(target, { recursive: true });
    for (const file of readdirSync(unpacked)) {
      if (!item.keep || item.keep(file)) cpSync(path.join(unpacked, file), path.join(target, file), { recursive: true });
    }
    writeFileSync(stamp, item.sha256);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}
console.log(`vendor 就绪：${vendor}`);
