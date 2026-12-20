# FE-IDE-ICONS：文件树图标 + 运行中可输入

## 工作目标

1. **文件树图标**：右侧工作区文件树不再用 `[D]` / `[F]` 文字，改为按类型区分的小图标（文件夹、Python、JS/TS、Markdown、JSON、HTML/CSS、文本/日志、图片、其它），一眼能分出目录和常见文件。
2. **运行中可输入**：Agent 执行任务时，输入框不再锁住，可以提前打好下一条（草稿）。**发送仍要等当前任务结束**：运行中发送按钮保持禁用、按 Enter 不发送、草稿保留；任务结束后用户手动发送（用户 2026-12-18 选定，不做排队/打断）。

现状：`setRunning(on)` 里 `el.input.disabled = on`、`el.btnSend.disabled = on`，`sendMessage` 遇到 `running` 直接 return；文件树在 `refreshTree` 里写死 `[D]` / `[F]`。

**本刀不做**：不引入图标库/打包工具（用内联 SVG）；不做排队自动发送、不做打断当前任务、不做后端并发多 run；不改文件树为可展开的树形结构。

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 |
|----|--------|----------|----------|
| **T0 图标** | `chat.js` 新增 `fileIcon(entry)`：按 `kind` 与扩展名返回内联 SVG；`refreshTree` 用它替换 `[D]/[F]`，返回上级 `‥` 换成上箭头图标；`chat.css` 给 `.tree-item .ico` 定尺寸与各类型颜色 | 文件树目录/常见文件类型可辨认 | `pytest tests/test_fe_chat_shell.py`：新增断言 `chat.js` 含 `fileIcon`、不再含 `"[D]"`。手测：打开右侧工作区，目录、`.py`、`.md`、`.json` 图标和颜色互不相同 |
| **T1 运行中可打草稿** | `setRunning` 去掉 `el.input.disabled = on`（发送按钮仍随运行禁用）；`sendMessage` 遇 `running` 仍 return，且**不清空**输入框；输入框 placeholder 在运行中提示「任务执行中，可先输入，结束后发送」 | 执行中能打字、草稿不丢，结束后手动发送 | `pytest tests/test_fe_chat_shell.py`：新增断言 `setRunning` 不再含 `el.input.disabled = on`、仍含 `el.btnSend.disabled = on`。手测见 T2 |
| **T2 手测（可选）** | `ensure_env -StartMissing` 后在对话壳里：发一个耗时任务，运行中在输入框打字并按 Enter | 真实交互下草稿行为正确 | 期望：能输入；Enter 不发送、文字仍在；任务结束后发送按钮恢复，点击正常发出。测后 `stop_env -AlsoApp` |

## 进度

- **T0 ✅（2026-12-18）**：`fileIcon` + `FILE_ICON_TYPES` 内联 SVG；浏览器确认根目录文件夹黄、`.md` 青绿、`.gitkeep` 灰，子目录返回上级为箭头、`.py` 蓝。
- **T1 ✅**：`setRunning` 不再锁输入框；运行中 placeholder 提示；`pytest tests/test_fe_chat_shell.py` 7 passed。
- **T2 ✅**：真模型下运行中打字并按 Enter，未发出、草稿保留、发送按钮禁用；任务完成后发送按钮恢复，点击正常发出第二条。测后 `stop_env -AlsoApp`。
- 本计划收口。
