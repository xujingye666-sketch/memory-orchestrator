# 隐私与安全

## 数据存在哪

| 数据 | 位置 |
| --- | --- |
| 记忆库：现状、待办、项目表 | 安装时选的文件夹，一个本地 Git 仓库 |
| 会话存档、搜索索引、运行记录 | Runtime 目录，默认 `%LOCALAPPDATA%\memory-orchestrator` |
| 本地模型 | Runtime 目录下的 `models\` |
| 应用设置 | `%APPDATA%\memory-orchestrator\settings.json` |

会话存档是各 AI 工具会话的整理版：保留你和 AI 的对话、执行的命令开头和报错末尾，**不做脱敏**。会话里贴过的密码、Key 会原样留在存档里；不想留的会话可以在应用里删除，或者开「无痕」会话。

## 什么会联网

| 时机 | 发往 | 内容 |
| --- | --- | --- |
| 语义检索选了云端服务 | 你配置的向量接口 | 记忆库内容、会话存档片段、发给 AI 的 12 字以上消息；Key 只发给保存它的那个服务 |
| 重排选了云端服务 | 你配置的重排接口 | 每次搜索的查询和候选片段 |
| 首次启用本地模型 | ModelScope、hf-mirror.com 或 Hugging Face | 只下载模型文件，下载后校验 SHA-256 |
| 应用启动 | GitHub Releases | 检查有没有新版本 |
| 向导安装 Git | winget（微软官方源） | 只在你点「自动安装 Git」时触发 |

选本地模型或关闭语义检索时，记忆内容不会离开这台电脑。本地模型服务只监听 `127.0.0.1`，需要带上安装时生成的随机 Key 才能访问；应用界面背后的本地服务也只监听 `127.0.0.1`，用每次启动时生成的令牌鉴权。

## 接入 AI 工具时改了什么

安装向导只会改动各工具里与记忆系统相关的部分：

- Claude Code、Codex：在各自设置里添加记忆 Hook，并安装一个 `agent-memory-vault` Skill。
- Antigravity：在 `~/.gemini/config/hooks.json` 里添加名为 `agent-memory` 的一组配置，并安装对应的 Skill。
- DeepSeek Harness：安装官方的 Claude Code Hook 桥接插件，并将它运行 Hook 时的默认沙箱设为「完全访问」（桥接执行 Hook 时拿不到会话自身的权限）。各会话仍按各自设置的权限运行，接入前向导会单独询问。
- 创建一个每 15 分钟运行一次的 Windows 计划任务 `AgentMemorySync`。

在应用里取消勾选某个工具，会移除它的记忆 Hook 和 Skill，后台也不再存档它的新会话，其他设置保持不变。

## 报告安全问题

请通过 GitHub 的 [私密漏洞报告](https://github.com/xujingye666-sketch/memory-orchestrator/security/advisories/new) 提交，不要开公开 Issue。
