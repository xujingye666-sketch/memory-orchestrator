# 记忆统筹：工程规范

面向参与开发的人和 AI。产品介绍见 [README.md](README.md)，设计取舍与维护流程见 [MAINTENANCE.md](MAINTENANCE.md)。

## 结构

| 目录 | 内容 |
| --- | --- |
| `runtime/` | 记忆系统本体：`scripts/memoryctl.py` 是唯一入口（读写记忆、检索、存档、安装、模型），`templates/vault/` 是新记忆库的初始文件，含记忆内容规范 `AGENTS.md` |
| `hosts/` | 各 AI 工具的 Hook 模板、共用的 Skill 模板 `skill/SKILL.md`、DeepSeek Harness 桥接 |
| `app/` | 桌面应用：React 界面、本地 Node 服务（经 `memoryctl` 读写）、Electron 外壳和打包，规范见 `app/AGENTS.md` |
| `tests/` | Runtime 的测试 |
| `vendor/` | `npm run vendor` 下载的嵌入版 Python 和 llama.cpp，不进 Git |

安装包把 `runtime/`、`hosts/`、`vendor/` 作为 payload 带上，`memoryctl setup` 把它复制到 Runtime 目录并接好各工具。

## 约定

- Runtime 只用 Python 3.14 标准库，不加第三方依赖（Ruff 和 ty 只在开发和 CI 里跑，版本锁在 `pyproject.toml`）。所有读写规则在 Runtime，应用只经 `memoryctl --actor human` 调用，不直接碰记忆库或状态库。
- 配置项和默认值以 `runtime/scripts/memory_config.py` 的 `DEFAULTS` 为准，不在文档里复制。
- Hook 和 Skill 里给 AI 用的命令写成不加引号、PowerShell、Bash、cmd 都能原样运行的路径，所以 Runtime 目录不能有空格和 shell 特殊字符。
- 文本文件一律 UTF-8、LF（`.cmd` 除外，见 `.gitattributes`）。用 Python 写文件时传 `newline="\n"`，否则 Windows 上会写成 CRLF。
- 代码、注释、提交信息用英文；界面文案和文档用简体中文。

## 开发与测试

需要 Windows、Python 3.14（`py -3.14`）、Node.js 24、Git。

```powershell
py -3.14 -B -X utf8 -m unittest discover -s tests
```

```powershell
py -3.14 -m pip install --group dev && py -3.14 -m ruff check && py -3.14 -m ty check
```

```powershell
cd app; npm ci; npm run check
```

- 测试只用临时目录里的记忆库、状态库和工具目录，模型用替身，不建计划任务。手动试运行时用 `app/README.md` 里的环境变量指向临时目录，别连自己正在用的记忆库。
- `tests/test_dsh_install.py` 要设 `DSH_INSTALL_TEST=1` 并联网，只在改到 DeepSeek Harness 接入时跑。
- 界面改动要在 1280px 和最小窗口 960px 下看过真实渲染。
- 改到应用在用的 `memoryctl` 子命令或输出时，同一次改动里改应用并跑它的测试。
