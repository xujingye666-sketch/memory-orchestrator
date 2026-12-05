# 桌面应用工程规范

产品行为以 `PRODUCT.md` 为准，视觉与交互以 `DESIGN.md` 为准，命令与环境变量见 `README.md`。仓库级约定见上级目录的 `AGENTS.md`。

- 界面用 React、TypeScript 和 Vite，外壳用 Electron；本地服务只监听 `127.0.0.1`，每个请求带访问令牌。
- 记忆库、状态库和安装的所有规则在 Runtime，服务端只经 `memoryctl` 使用：安装前用 payload 里的 Python 跑 payload 的 `memoryctl.py`，安装后用 Runtime 配置里的 Python 跑 Runtime 的。
- 服务端测试在临时目录里跑真实的 `memoryctl.py`（需要 `py -3.14`），不连自己在用的记忆库。
- 改完至少跑 `npm run check` 和 `npm run build`；界面改动在 1280px 和最小窗口 960px 下看过真实渲染。
