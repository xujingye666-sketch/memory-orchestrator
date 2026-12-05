# 第三方组件

记忆统筹的安装包附带下列组件，各自遵循其许可证。

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [Python](https://www.python.org/)（Windows 嵌入版） | 运行记忆系统的 Runtime | [PSF License](https://docs.python.org/3/license.html) |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | 在本机运行向量和重排模型 | MIT |
| LLVM OpenMP（随 llama.cpp 分发） | llama.cpp 的并行计算 | Apache-2.0 with LLVM Exception，见安装目录 `payload/llama/LICENSE-LLVM-OpenMP` |
| [Electron](https://www.electronjs.org/) 与 Chromium | 桌面应用外壳 | MIT；Chromium 各组件见安装目录 `LICENSES.chromium.html` |
| [React](https://react.dev/)、[Phosphor Icons](https://phosphoricons.com/)、[electron-updater](https://github.com/electron-userland/electron-builder) | 界面与自动更新 | MIT |

本地模型不在安装包里，首次启用时从下列来源下载并校验 SHA-256：

| 模型 | 用途 | 许可证 |
| --- | --- | --- |
| [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF) | 语义向量 | Apache-2.0 |
| [Yuanbao-Reranker-0.6B](https://huggingface.co/Yuanbao-Search/Yuanbao-Reranker-0.6B)（[GGUF 转换](https://huggingface.co/ai-babai/Yuanbao-Reranker-0.6B-GGUF)） | 重排 | Apache-2.0 |
| [bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3)（[GGUF](https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF)） | 重排（可选） | Apache-2.0 |
