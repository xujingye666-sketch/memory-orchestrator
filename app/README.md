# 记忆统筹桌面应用

记忆系统的安装向导和管理界面。它做什么、边界在哪，见 [PRODUCT.md](PRODUCT.md)；视觉规范见 [DESIGN.md](DESIGN.md)。

```powershell
npm ci
npm run dev
```

`npm run dev` 输出一个带访问令牌的本地链接，用浏览器打开。其他命令：

| 命令 | 作用 |
| --- | --- |
| `npm run check` | 类型检查和测试 |
| `npm run build` | 构建界面 |
| `npm run desktop:dev` | 构建后在 Electron 里打开 |
| `npm run desktop:dist` | 下载 vendor、构建并打包安装程序到 `release/` |

## 指向临时目录

不设变量时，应用用 `%APPDATA%\memory-orchestrator\settings.json` 里记的 Runtime 目录，没有就让 `memoryctl` 选默认目录，也就是你自己在用的那套。开发和手动试运行时把它们指到临时目录：

| 变量 | 作用 |
| --- | --- |
| `MEMORY_ORCHESTRATOR_RUNTIME` | Runtime 目录；目录里没装过时打开就是安装向导 |
| `MEMORY_ORCHESTRATOR_SETTINGS` | 应用设置文件 |
| `MEMORY_ORCHESTRATOR_NO_TASK` | 设为 `1` 时安装不建计划任务 |
| `MEMORY_ORCHESTRATOR_PAYLOAD` | 安装用的 payload 目录，默认是本仓库（打包后是安装目录的 `resources/payload`） |
| `MEMORY_ORCHESTRATOR_PORT` | 本地服务端口，开发代理同步使用 |
| `MEMORY_ORCHESTRATOR_STATIC_ROOT` | 构建后的界面目录 |
| `MEMORY_ORCHESTRATOR_API_TOKEN` | 固定访问令牌，不设则每次启动随机生成 |

向导会接上 `USERPROFILE` 下找到的 AI 工具，试运行时把 `USERPROFILE` 和 `LOCALAPPDATA` 也指到临时目录，免得改到自己的工具设置。
