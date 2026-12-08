# 维护

结构和开发约定见 [AGENTS.md](AGENTS.md)，记忆内容规则见 [runtime/templates/vault/AGENTS.md](runtime/templates/vault/AGENTS.md)。本文件记录改动流程、发布方法和那些从代码里看不出理由的取舍。

## 改动流程

1. 改源码，按影响范围跑相关测试（见 AGENTS.md）。宿主协议变化时先核对上游实现；只有受影响的行为依赖真实宿主时才补真实会话检查。
2. 改记忆内容模型时同步 `runtime/templates/vault/AGENTS.md`；`memoryctl setup` 会把新规则写进已有的记忆库并提交。
3. 改 Hook、Skill 模板或 Runtime 后，在自己的机器上用应用的「修复安装」（或 `memoryctl setup`）同步，不要手改各工具里的副本。
4. DeepSeek Harness 的 Hook、插件或 patch 的有效配置变了，要重启 DeepSeek Harness 才生效。

## 发布

1. 改 `app/package.json` 的 `version`。
2. 等 main 上的 CI 通过（测试，以及在干净的 Windows 上打包后真实走一遍安装向导），推送带说明的标签 `git tag -a v<版本>`，说明写给用户看，会成为 Release 的更新说明。Release 工作流打出安装包，在干净的 Windows 上静默安装，用中文路径的 Runtime 目录再走一遍向导，再让装好的应用从本机临时更新源升级到下一个版本号（验证提示、下载、安装、重启和自动修复安装），都通过后才把安装包和 `latest.yml` 发到 GitHub Release。
3. 已安装的应用启动时检查 Release，用户点「升级并重启」后安装；新版本第一次启动时自动「修复安装」，让各工具的 Hook 用上新 Runtime；失败时记进应用设置旁的 `repair-errors.log`（含用时，能分出卡住和报错），下次启动再试。

本地打包：`cd app; npm run desktop:dist`，安装包在 `app/release/`。

vendor 里 Python 和 llama.cpp 的版本与 SHA-256 写死在 `app/scripts/vendor.mjs`；升级它们时一并更新哈希和 THIRD_PARTY_NOTICES.md。

## 安装与回退

- `memoryctl setup` 是唯一的安装器，应用的向导和「修复安装」都调它。它从 payload 复制 Runtime（源码不再有的已安装文件删掉），按选择接上或移除各工具，建计划任务，`--verify` 只报告差异。它不覆盖已有的配置、状态库、日志和存档。
- 默认 Runtime 目录是 `%LOCALAPPDATA%\memory-orchestrator`；用户名带空格且磁盘不生成 8.3 短名时，退到 `%ProgramData%\memory-orchestrator`，并把它的权限收紧到只有当前用户、SYSTEM 和管理员能进（里面有 Key 和全部会话）。首次安装失败时删掉刚写的配置：有配置才算装好，向导下次照常出现。
- 只改各工具里属于记忆系统的条目：Claude Code 和 Codex 按命令里的 `memory_hooks.py` 识别，Antigravity 只替换 `agent-memory` 组，DeepSeek Harness 的 `~/.dsh/hooks/agent-memory.json` 整份归本系统。
- 回退 Runtime：装回旧版应用后「修复安装」。记忆库用它自己的 Git 历史回退。
- 状态库 `state.sqlite` 可以从存档重建索引，但会丢掉会话编号、读取基线和无痕标记；`archive/` 不是派生数据。配了 `backup_root` 时后台每天把记忆库的 Git bundle、`archive/` 和状态库打成一个 zip，只留一份。

## 运行约束

- 需要 Python 3.14：DeepSeek Harness 的转录要用标准库 `compression.zstd`。安装包自带嵌入版 Python，不用系统的。嵌入版不把脚本所在目录加进 `sys.path`，所以各入口脚本自己加。
- Hook 命令经 shell 执行，所以 Runtime 和 Python 路径不能含空格或 shell 特殊字符。`memoryctl.cmd` 临时切到 UTF-8 代码页读配置里的 Python 路径，路径可以有中文。应用不经 cmd，直接用配置里的 Python 跑 `memoryctl.py`，因为 cmd 会改写参数里的 `%变量%` 和 `^ & |`。
- 计划任务用 `pythonw` 启动，Runtime 起控制台子进程都要带 `CREATE_NO_WINDOW`，否则会闪窗。
- memoryctl 只按各宿主自己的环境变量认会话（`CLAUDE_CODE_SESSION_ID`、`CODEX_THREAD_ID`、`DSH_SESSION_ID`、`ANTIGRAVITY_CONVERSATION_ID`）；认不出时 save 报错，不降级成人工保存。
- 桌面编辑由 Runtime 核对打开时的版本再写入提交；回滚绑定预览时的版本，目标文件有未提交改动时拒绝。
- 运行日志过大时轮转成 `<名称>.old.jsonl`，只留一份。

## 记忆内容

- 现状只留「环境事实」「正在做」，上限 1.5 KB：用户说过的话和做过的决定常常只对当时成立，记忆不能约束之后的会话；进度和经过会过时又只增不减，交给存档和 Git。上限逼着删内容。
- 开场现状等第一条消息才注入（UserPromptSubmit），因为 SessionStart 看不到消息内容，判断不了无痕；恢复和压缩后由 SessionStart 再注入。
- 注入的文字除了数据，只带当场要用的话（待办怎么处理、告警要转告、现状已用多少字节），写在 Skill 里模型不一定读到。注入里的命令和 Skill 里的命令是同一种写法，因为会话第一次用记忆命令时多半是照注入抄的。改注入命令时别用 Windows PowerShell 5.1 不认的写法（`&&`、`||`），Antigravity 的命令走 5.1。
- 无痕：第一条消息去掉首尾空白后正好是「无痕」时，状态库记一条 `incognito` 事件并拦下这条消息。Claude Code、Codex 返回 `decision: block`；DeepSeek Harness 桥接转成拒收；Antigravity 用 `errorMessage` 加 `terminationBehavior: terminate`，这条消息会留在对话历史里。之后各 Hook 只注入一句无痕说明，免得模型照全局规范自己去翻记忆。分叉和侧边对话按根会话继承无痕，自己发「无痕」不算，因为它们已带着根会话的内容。存档跳过整条分叉链上有无痕的转录。

## 检索

- 存档按「一问一答」切成片段：一轮的问答，加上这轮的报错（最多 3 条）和改过的文件名；命令不进片段。片段约 900 字，按段落、句子和代码块切，后续片段开头重复问题；默认返回 5 段：对照里更碎的片段并没有更准。命令曾单独成片段，占了六成片段和四成多的检索结果；在 61 道真实检索题上去掉命令不降排序，还把检索前 5 里的命令片段从 42% 降到个位数（把命令压缩附在对话后的做法排序相当、噪声多一倍）。
- 太短不带话题的回复（「继续」「2吧」，不到 `memory_index.POINTER_MIN_CHARS` 字）按上一个带话题的问题检索。`archive.strip_patterns` 里的正则先从每条消息开头删掉，留给每条回复都带的固定开场白这类个人习惯，开源默认为空。
- 子代理和委派任务默认不进检索和指针：它们的结论汇报回了派出它们的会话，内部多是试错；侧边对话是用户自己问的，照常检索。
- 检索融合关键词（BM25）和向量，再重排；向量或重排调不通只影响排序，连续多轮失败会在开场告警。
- 记忆指针按片段算：一个片段的分数是它比项目内其他候选高出几个标准差。比过的做法里，按片段把正确会话排第一的次数最多，按会话首问或全部提问的向量明显更差。被好几个会话指过、从没被展开的会话不再当指针。
- 指针阈值和话题门槛都属于向量模型，换模型后要重标。「校准」用存档里的真实提问回放（排除提问所属的会话），让得到指针的提问约占四分之一（`memory_index.POINTER_SHARE`），按意思带出话题待办的约占 2%（`TOPIC_SHARE`，智谱 0.7 时的实测比例）。模型目录里本地 Qwen3 的门槛是在 400 条真实提问上这样标出来的，新用户不用等存档攒够就能用。
- 本地模型的选型来自 40 道真实问题的对照（答案池由大模型逐条判定相关性，并剔除答案原文泄进问题的题）（答案排第一 / nDCG）：Qwen3-Embedding-0.6B + Yuanbao-Reranker-0.6B 最好，23/35、0.72；云端智谱 embedding-3 不重排 15/27、0.52；Qwen3-Reranker-0.6B 反而让排第一变少。bge-reranker-v2-m3 是备选。
- 本地模型由 llama.cpp 的 router 模式按需加载，空闲 10 分钟卸载，进程优先级低于正常，避免和游戏、编译抢资源。模型必须整模型放在一块 GPU 上（`n-gpu-layers = 99` 加单一 `device`），否则 llama.cpp 会拆到独显和核显上，慢一个数量级。`memoryctl models probe` 在每个设备上实测，选向量正常里最快的。重排速度按一次搜索的 30 条候选整批实测（预热后再测一次）：按少量文档放大会把 GPU 每批的固定开销算好几遍，笔记本独显会被误判成太慢。重排 30 条超过 3 秒的机器，向导不开本地重排。
- 模型下载按 ModelScope → hf-mirror → Hugging Face 的顺序，8 段并行、可续传，校验 SHA-256。
- 云端接口默认走系统代理（`network.system_proxy`），本地模型从不走代理。
- 改云端设置时不填 Key 就沿用已存的，但只限同一个服务（接口域名不变）；换了域名必须重新填，免得把旧 Key 发给新服务。配置由多个进程改写，`memory_config.update` 加文件锁后再读改写。

## 原始存档

宿主会删转录，所以后台每轮把有变化的会话清洗后存到 Runtime 的 `archive/<宿主>/<会话 id>.jsonl`。只扫安装时勾选的工具：取消勾选后它的新会话不再存档。源转录被裁剪或删除时，已存档的内容保留，新消息按顺序合并（命令按开头、报错按结尾对齐，清洗规则变了也对得上）。

- 清洗见 `memory_transcripts.py`：保留用户和助手的话、命令（去掉外层 shell、切目录和编码设置）、报错末尾，不留压缩摘要、宿主通知、只调度宿主的斜杠命令和记忆系统自己的命令，不脱敏。用户在提问框里的选择、斜杠命令的参数和附件的文件名算用户的话。
- 另记 Skill（各宿主读到的技能目录名）、用工具改过的文件、所有工具的报错；存档头记模型、各工具调用次数（MCP 记为 `mcp__服务__工具`）和 Token（未走缓存的输入、缓存命中、输出）。转录被裁剪后按各项取大合并。
- 别人开的会话嵌套存在派出它的会话下（存档头的 `parent`、`role`）：子代理（Claude 在转录子目录里，Codex 看 `parent_thread_id`，DeepSeek Harness 看 header 的 `delegationDepth`，Antigravity 看 `conversation_summaries.db`）、委派任务、侧边对话（Antigravity 的 `conversation_parents`，Codex 的 side conversation 去掉继承来的历史）。委派任务看不出谁派的：Codex 的 `thread_source` 为 `codex-delegate`，Antigravity CLI（`~/.gemini/antigravity-cli`）的会话都算；委派工具在输出末尾写 `thread: <id>` 或 `conversation: <id>`，派它的会话据此认领，认领不到的挂在项目下。委派工具给子进程设环境变量 `AGENT_MEMORY_SUBAGENT=1`，Hook 就不对它注入。无痕和排除目录沿父链任意深度继承：被挡下的会话自己也记成无痕，它派出的子代理再派的会话照样挡住；无痕或排除目录里的会话认领的委派任务一并标成无痕；先存了档、后来才知道上级无痕的，下次刷新索引时移出。删除会话连带它下面的会话，项目归属跟根会话走。
- 清洗或存档规则变了就提高 `memory_raw.ARCHIVE_FORMAT`：下一轮后台存档按新规则清洗所有旧存档，再把有存档的会话和它们下面的会话按盘上还在的转录重读一遍补齐；用户删过、排除或无痕的会话和它下面的会话不重读，有新内容才再存。切片规则变了提高 `CHUNKING`，下次刷新重切所有会话。
- 用户分叉的会话各自存档，指针不指回原会话；Claude 的分叉先复制原会话各行，并进原会话的存档。
- Stop 的补写提醒按上下文增长计，各宿主 usage 和压缩标记的解析集中在 `memory_hooks.py`，宿主升级后用真实转录核对。

## DeepSeek Harness 适配

- 用官方 `@deepseek-ai/dsh-hooks-claude-code` 桥接。它的 peer 依赖精确匹配 DeepSeek Harness 版本，所以安装时按 `dsh --version` 装对应版本，在 desktop profile 的 `cordis.patch.yml` 里维护一个标记块。升级 DeepSeek Harness 后「修复安装」再重启它。
- `hosts/dsh/prepare.py` 校验上游生命周期结构后接入 `lifecycle.js`，结构不符就停下，先查明语义再适配。pnpm 的文件和缓存是硬链接，补丁要写新文件再原子替换。
- 桥接执行 Hook 时没有会话权限，落在默认沙箱上，所以 patch 把默认设为 `danger-full-access`。不能用 `workspace-write`：Windows 后端要求根目录对当前用户是「完全控制」，还会以低完整性运行 Hook，子进程管道受限。
- 首条真实用户消息才触发 SessionStart；Hook 出错也退出 0，要看 stderr 和 Hook 日志。`dsh headless` 用不了桌面版的登录，真实实测只能在桌面应用里发消息。
- 调 DeepSeek Harness CLI 时局部设 `__COMPAT_LAYER=RunAsInvoker`：桌面程序被设成以管理员运行时，后台 `.cmd` 会退出 0 却没有输出。

## Antigravity 适配

- 只适配 Antigravity 2.0 桌面版（数据在 `~/.gemini/antigravity`）。用户级钩子是 `~/.gemini/config/hooks.json`，改动不用重启。钩子经 `cmd /c` 执行，工作目录是 `hooks.json` 所在目录，所以项目按载荷里的 `cwd` 认。
- PreInvocation 在一轮里每次调模型前都跑，只有 `invocationNum` 为 0 的那次带新消息。注入用 `injectSteps` 的 `systemMessage`。
- 转录是 `brain/<会话 id>/.system_generated/logs/transcript_full.jsonl`，不含工作目录和父会话，这两项只读打开同目录的 `conversation_summaries.db`；会话还没入库时先不存，下轮再试。侧边对话（Quote）单独存档，挂在它的父会话下。
