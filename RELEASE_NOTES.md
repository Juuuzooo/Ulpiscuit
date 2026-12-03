# 乌尔饼干 Ulpiscuit · 发布说明 / Release notes

[简体中文](#简体中文) · [English](#english)

## 简体中文

- 使用 `moss serve` 启动工作区后，浏览器默认显示深蓝色的 `ulpiscuit-ui` 界面。从顶栏打开「历史对话」可分页回看当前工作区的完整问答，返回聊天时保留未发送的草稿。模型继续使用五区记忆流程。
- 页面发现服务已切换工作区时，会暂停发送并清除旧草稿和历史。重新连接后可核对当前工作区，旧服务迟到的回复也会丢弃。
- 在线模型给出的答前记忆判断有 JSON 或证据校验错误时，系统会反馈具体问题并重新请求判断。超时或部分临时服务错误也可触发恢复。每次发送最多自动重试这一步一次，可能产生额外费用。若仍失败，可点击「重试本轮」继续原轮次。
- 使用 `--model dsh` 启动时，记忆判断、总结、压缩、跨段交接、事件比对、草稿和校正的模型请求均由 DeepSeek Harness 处理。
- 在项目根目录运行 `python -X utf8 -B -m unittest discover -s tests` 可执行本地回归测试。发布包提供中英文使用指南和五区回放。
- 可先使用本机模拟模型验证 DSH 通路，再用自己的 DeepSeek API 密钥测试真实对话。[启动与验证](docs/使用指南.md#deepseek-harness)

本地网页和内置离线示例使用简体中文。真实模型在陌生对话中的表现仍待评测。

## English

- Workspaces started with `moss serve` now use the dark blue `ulpiscuit-ui` interface by default. Open **历史对话** (Conversation history) in the top bar to page through the current workspace’s complete exchanges. Returning to the chat preserves your unsent draft. Model calls continue to use the five-area memory flow.
- When the page detects a workspace switch, it pauses sending and clears the old workspace’s draft and history. You can check the new workspace name after reconnecting. The page discards late replies from the previous service.
- If an online model’s memory selection contains invalid JSON or fails evidence validation, Ulpiscuit gives the model the error and requests a new selection. Timeouts and some temporary service errors can also trigger recovery. Each submission allows one additional, potentially billable selection request. If it still fails, click **重试本轮** (Retry this turn) to resume the same turn.
- Run with `--model dsh` to route model calls for memory selection, summarization, compression, handoffs, event matching, drafting, and response checking through DeepSeek Harness.
- Run `python -X utf8 -B -m unittest discover -s tests` from the project root for the local regression suite. The package includes Chinese and English user guides and a five-area memory replay.
- Verify DSH against a local model stub, then use your own DeepSeek API key to try a real conversation. [Setup and verification](docs/user-guide.en.md#deepseek-harness)

The local interface and bundled offline demo use Simplified Chinese. Model behavior in unfamiliar conversations remains to be evaluated.
