# Video Vocabulary Classifier MCP

本地/链接视频的**抽帧 + OCR + 临时词表 + Agent 视觉理解分类** MCP server（stdio）。

不是把关键词硬贴成标签：服务只抽帧、跑 RapidOCR、按本次词表找 OCR 线索并生成候选片段与带时间码联系表，把联系表作为 **MCP ImageContent** 发给主 Agent；Agent 看图后提交最终片段类别与视觉证据，服务校验后保存。

## 词表不固定

词表**随每次调用给出**，任务结束后不沿用：

- 传 `vocabulary`（对象/数组），例如：
  ```json
  [{"category":"战斗","keywords":["战斗","攻击","技能"]},{"category":"美食","keywords":["美食","拉面","寿司"]}]
  ```
- 或 `vocabularyPath` 指向 JSON。也支持简写 `{"战斗":["攻击","技能"],"美食":["拉面","寿司"]}`。
- 每个任务快照在 `<jobDir>/input_vocabulary.json`；`submit` 只接受该次词表类别、关键词。候选片段只是 OCR 子串命中，不是最终结果；没有文字的视觉类别必须由 Agent 看图理解。

## Tools

| MCP tool | 用途 |
|---|---|
| `scan(target, vocabulary?, vocabularyPath?, intervalSeconds?, maxFrames=18)` | 本地视频绝对路径或抖音/B站链接（也可 BV 号）→ yt-dlp/ffmpeg 抽帧 → RapidOCR → 词表命中候选 → 返回文字 + JPEG 联系表图片块。 |
| `read(jobId)` | 重新读逐帧 OCR/候选/最终标签，并再次附联系表图片。 |
| `submit(jobId, segments, notes?)` | Agent 提交 `[{start,end,categories,evidence,keywords?,frames?}]`；校验词表类别、时间、关键词与证据完整性，写 `classification.json`/`.md`。 |

连 DSH 时工具带前缀：`mcp__video_visual__scan` 等。

## 安装

需要 Python 3.11+、Node.js 18+、系统 `ffmpeg` / `ffprobe`。RapidOCR 首次运行可能准备/下载 ONNX 模型，缓存后可离线。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python server.py   # stdio MCP server，由 MCP client 启动
```

DSH 接入示例见 `examples/dsh-mcp-client.patch.yml`（替换路径；`serverName: video_visual`）。其他 MCP 客户端把 command 设为该 Python，args 指向 `server.py`。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `VIDEO_TOOLS_PYTHON` | 启动 server 的 Python | worker 解释器 |
| `VIDEO_TOOLS_NODE` | PATH 中 `node` | 内部桥接 |
| `VIDEO_CLASSIFY_OUTPUT_ROOT` | `~/video-tools-output/visual` | 任务输出目录 |
| `VIDEO_TOOLS_COOKIES` | 无 | 可选 cookies.txt 绝对路径，给需要登录的链接 |
| `VIDEO_TOOLS_FFMPEG`/`VIDEO_TOOLS_FFPROBE` | ffmpeg/ffprobe | 可执行文件覆盖 |

## 输出

`<root>/<jobId>/input_vocabulary.json`、`scan.json`（逐帧原始 OCR、OCR 分数、词表命中、候选）、`frames/frame_*.jpg`、`frames/sheet_*.jpg`、`classification.json`、`classification.md`。

## 参数与局限

- 默认最多抽 18 帧；间隔约按 `时长 / 18` 自适应（默认下限 1s），`intervalSeconds` 可加大，`maxFrames` 可至 60。帧多会更细但更耗图片上下文。
- **OCR 只是辅助**：实测中 RapidOCR 会把“攻击”读成“玫击”、“寿司”读成“寿间”，所以词表匹配只是归一化（NFKC/小写/去空白标点）后的精确子串命中，不做语义自动纠错；最终标签靠 Agent 看联系表纠正/确认。
- 只处理看得见/OCR 得到的内容；只能从语音听到的主题请用 [Video ASR Proofreading MCP](https://github.com/JUN790665436/video-asr-proofreading-mcp)。
- 抖音真实链接尚未实测（yt-dlp 路径按支持处理，可能需要 cookies）；B 站公开链接/本地视频已实测。B站链接下载可能受平台/登录影响。
- Windows 桌面使用微软雅黑字体写时间码；其他系统回退 Pillow 默认字体（时间码仍可读）。

## 验证

12s 合成三场景本地视频：6 帧 RapidOCR → 候选 战斗 0–4s、美食 4–8s、宠物 8–12s → 通过真实 MCP 客户端 `scan` 收到 `TextContent + ImageContent(image/jpeg)` → Agent 看了返回的联系表，确认 OCR 误读并用视觉证据提交 3 段 → `classification.json` 状态 `reviewed`。已在 DSH 中用 `@deepseek-ai/dsh-mcp-client` 以 `serverName: video_visual` 接入。

## 许可

代码 MIT。RapidOCR、ONNX Runtime、yt-dlp、FFmpeg 等第三方组件有各自许可；不附模型/权重。请确保上传/处理的视频和词表已获授权。
