# Comic Studio 漫画工作室

在本地用 Web UI 或 CLI 从故事写到成品。Python 负责作品记忆、分镜、选片、存档和 Pillow 排版，兼容 OpenAI 的语言模型负责文字生成，Colab 上的 FastAPI 节点只接收单次绘制任务。模型常驻显存，章节状态由本机管理。

[完整创作与 CLI](docs/USER_GUIDE.md) · [配置与提示词](docs/CONFIGURATION.md) · [架构、存档与接口](docs/ARCHITECTURE.md)

- 策划、编剧、摘要、导演、标签编译五个文本阶段可分开执行。支持直接粘贴正文、手工拆镜和逐格修改英文提示词。
- 原创角色可用角色卡与 IP-Adapter 参考图。已知作品角色可免建库，含库外角色的整格走文字标签。
- Web 端支持异步批绘、取消剩余任务、历史版本选片、单格重绘和 Img2Img 精修。
- 03 剧本页支持折叠阅读、修改归档章节、按最新正文重新生成摘要和确认删除。删除保留其余章号及图片，详见[章节管理](docs/USER_GUIDE.md#管理已归档章节)。
- 草稿与归档章节分别保存分镜、标签、历史版本和导出记录。选好图后可离线导出逐张 JPEG、Webtoon 长图及切片或 B5 拼页。

从侧栏的[回收站](http://127.0.0.1:7860/?tab=trash)可恢复已删除作品及当前作品的章节。章号冲突时另分配空闲编号，已有分镜和图片保持原样。支持单项永久删除和一键清空，需两次确认。清空范围及图片保护规则见[回收站使用说明](docs/USER_GUIDE.md#永久删除与一键清空)。

## Agent 工作流

**由你决定何时进入下一步。** 顶栏的五个节点对应四个文本角色和一个 GPU 绘图阶段。另有一个摘要 Agent，在归档时调用。各阶段通过本地存档交接，你可以跳过策划，直接粘贴正文，也可以从手工分镜开始。

```mermaid
flowchart TD
  M[(作品设定、角色与章节记忆)] --> P[03 策划]
  P -->|检查大纲和出场角色| S[03 编剧]
  M --> S
  S --> D[编辑并保存正文]
  U[自行撰写] --> D
  D -->|可选归档| A[摘要 Agent]
  A -->|定稿与摘要供后续章节使用| M
  D --> B[04 导演拆镜]
  A -->|选中归档章| B
  B --> E[逐格调整并保存分镜]
  H[手工插入镜头] --> E
  E --> C[04 标签编译]
  C -->|核对英文提示词| R[05 GPU 绘图]
  R --> V{预览历史版本}
  V -->|重抽或精修| R
  V -->|每格选好保留图| L[本地加对白与导出]
```

| 阶段 | 读取什么 | 完成后在哪里接手 |
|---|---|---|
| 策划 `plan` | 人物关系、历史摘要、近期正文和本章构想 | 03 检查大纲 `current_outline` 和出场角色 |
| 编剧 `script` | 长期记忆、大纲或独立写作要求 | 03 修改正文草稿 `draft_script` 并保存 |
| 导演 `board` | 当前章已保存正文、格数、导演风格和镜头偏好 | 04 检查 `storyboard`，调整顺序、角色、动作和对白 |
| 标签编译 `compile` | 每格描述、角色资料和补充要求 | 模型生成英文标签，本地组合画风和附加词。04 确认绘制任务 `manga_page` 中的 `final_prompt` |
| 绘图 `render` | 已编译任务、生成参数和可选参考图 | 05 查看 `panel_cache` 的版本，保留、备选或打回 |
| 归档支线 `archive` | 已保存的草稿正文 | 03 查看定稿和摘要，草稿漫画工作区随之绑定到正式章号 |

**以 6 格为例。** 从已保存的正文开始，正常拆镜请求 1 次，全部编译逐格请求 6 次，全部绘制向 GPU 请求 6 次，重试另计。只改对白位置或版式，直接本地导出即可。

**已保存分镜，05 却选不到格号？** 章节栏的「6 格」统计分镜，「已绘 0 格」统计图片。05 的「本次绘制」只列已编译任务。核对作品和章节，回到 04 点「编译全部已保存分镜」，或先点「仅编译这张」试一格。不要为找回分镜再次点「生成分镜」，这会重置本章的任务和选片。

点击顶栏节点查看进度、模型输出与错误。详见[任务查看与重试](docs/USER_GUIDE.md#查看任务与重试)和[Agent 调用与存档](docs/ARCHITECTURE.md#agent-调用与存档)。

## 系统数据流

```mermaid
flowchart LR
  W[本机 Flask Web] --> S[本地 Python 工作流]
  C[本机 CLI] --> S
  S <-->|设定、正文、分镜与标签| L[LLM API]
  S <-->|作品、会话、章节| D[(本地 JSON)]
  S <-->|提示词、可选图片与返回 PNG| T[Cloudflared 隧道]
  T <--> G[Colab FastAPI / SDXL]
  S --> F[(本地原图与版本)]
  F --> P[Pillow 气泡与排版]
  S --> P
  P --> O[逐张 JPEG / Webtoon / B5]
```

**数据边界**　调用语言模型会发送相应设定和文本。绘制会发送正负提示词、参数，以及启用时的参考图或精修原图。仅编辑、选片和重新排版可在本地完成。请勿公开密钥、临时隧道、存档或包含这些信息的日志。

## 5 分钟快速启动

以下命令在项目根目录的 PowerShell 中执行。首次下载依赖与模型、加载显存的时间另计。只浏览存档或重新排版时可跳过 Colab 和连通性检查。

### 1. 安装本地依赖

建议使用 Python 3.11 和独立环境。若已激活项目环境，可从安装依赖开始。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

编辑根目录 `.env`，将占位符替换成自己的值。暂时不用的服务可留空，已有配置无需覆盖。

```dotenv
VENICE_API_KEY=<文本服务密钥>
GPU_SERVER_URL=<编号4的服务单元输出的HTTPS根地址>
GPU_SERVER_API_KEY=<与Colab一致的共享密钥>
```

| 用途 | 需要填写 | 可选覆盖 |
|---|---|---|
| AI 文本生成和归档摘要 | `VENICE_API_KEY` | `VENICE_BASE_URL`、`VENICE_MODEL`（后备值，见[阶段模型](docs/CONFIGURATION.md#agent-模型与参数)） |
| GPU 检查与绘制 | `GPU_SERVER_URL`、`GPU_SERVER_API_KEY` | 无 |
| 存档、图片与中文字体 | 无 | `STORY_SAVE_PATH`、`OUTPUT_DIR`、`FONT_PATH` |

[配置手册](docs/CONFIGURATION.md)列出默认值。更改环境变量或 YAML 后重启本地服务。

### 2. 启动 Colab GPU

在 Colab 打开 [colab_gpu_server.ipynb](colab_gpu_server.ipynb)，选择 GPU 运行环境。在 Secrets 设置 `GPU_SERVER_API_KEY` 并允许笔记本读取。模型下载需要鉴权时再设置 `CIVITAI_API_KEY`。建议将两个 `_OVERRIDE` 输入框留空。

| 运行单元 | 操作与检查 |
|---|---|
| 1 | 安装远端依赖、aria2 与 Cloudflared。 |
| 未编号 | 运行挂载 Google Drive 的单元并授权。步骤 3 会加载 `/content/drive/MyDrive/comic_loras/geminicat_il.safetensors`，请先核对文件是否就位。 |
| 2 | 检查 `MODEL_URL` 与 `FILENAME`，下载 SDXL 底模。已有同名文件超过 1 GiB 时跳过下载。 |
| 3 | `MODEL_PATH` 留空沿用上一步文件，等待底模、视觉编码器、LoRA 和 IP-Adapter 加载完成。 |
| 4 | 启动 FastAPI 和临时隧道，保持单元运行。将打印的 HTTPS 根地址填入本机 `GPU_SERVER_URL`，不要加 `/health`。 |

### 3. 检查并启动网页

```powershell
python -m comic_studio.cli health
python -m comic_studio.web
```

如需跟踪工作台日志，在另一个 PowerShell 窗口进入项目根目录后运行以下命令。异步任务的报错也可在顶栏节点中查看。

```powershell
Get-Content .\data\logs\studio.log -Tail 50 -Wait -Encoding UTF8
```

检查结果应包含 `status` 为 `ok`、`gpu` 和 `vram_allocated_gb`。浏览器打开 [本地工作室](http://127.0.0.1:7860/)。Windows 也可在已安装依赖的 Python 环境中运行 `.\Studio.cmd`。本机 Web 仅接受 `127.0.0.1` 或 `localhost`。

首次试用可在 [00 漫画书架](http://127.0.0.1:7860/?tab=shelf) 新建作品，或在空书架时直接到 01 保存作品，03 输入标题和一段正文并保存，04 生成 1 张分镜并编译，05 绘制后仅重新排版导出。拆镜与编译需要文本服务，出图需要 GPU。

**结束使用**　等待当前格完成，按 Ctrl+C 停止本地 Web。停止 Colab 编号 4 的服务单元后，再断开并删除 GPU 运行时，避免闲置消耗额度。关闭本地浏览器不会释放远程 GPU。

## 目录导航

下列数据路径为默认位置，运行时按需创建。章节 JSON 引用图片文件，备份时请一起保存数据和输出目录。

```text
.
├── README.md
├── docs/                          操作、配置与开发手册
├── Studio.cmd                     Windows 网页启动入口
├── requirements.txt               本地 Python 依赖
├── .env.example                   环境变量样例
├── .env                           本机私有设置
├── colab_gpu_server.ipynb         远端模型、接口与隧道
├── config/studio.yaml             故事、角色、画风、绘制和排版预设
├── prompts/                       五份外部文本模板
├── comic_studio/
│   ├── web.py                     Flask 页面、表单和 API
│   ├── cli.py                     命令行入口
│   ├── config.py                  环境变量与 YAML 校验
│   ├── workflow.py                大纲、正文、归档、分镜、编译
│   ├── characters.py              角色卡、参考图与权重
│   ├── editing.py                 人工修改与图片导入
│   ├── recycle.py                 回收站范围核对、图片引用检查和永久删除
│   ├── projects.py                书架索引、首次迁移和作品回收
│   ├── storage.py                 JSON 读写与归档恢复
│   ├── chapters.py                章节映射和进度摘要
│   ├── session.py                 选片、排序与状态变更
│   ├── jobs.py                    后台任务、进度事件与取消信号
│   ├── render_queue.py            Web 批次与取消
│   ├── renderer.py                逐格生成与导出
│   ├── llm/                       client.py、writing.py、storyboard.py
│   ├── drawing/                   compiler.py、prompts.py、gpu_client.py、layout.py
│   ├── templates/                 Jinja 页面与表单
│   └── static/                    pipeline.js 任务面板、workflow.js 交互与 studio.css
├── data/
│   ├── workspace.json             书架索引和活动作品
│   ├── projects/<project_id>/
│   │   ├── story_save.json        作品、角色、定稿及摘要
│   │   ├── session_state.json     活动章节、大纲及正文草稿
│   │   ├── comic_chapters/        草稿和各章漫画工作区
│   │   ├── exports/               按 draft 或 ch_N 分目录存放成品
│   │   ├── deleted_chapters/      待恢复的章节备份
│   │   └── restored_chapters/     已恢复的原始快照
│   ├── trash/                     已删除作品的数据目录
│   └── refs/                      本地参考图与裁切缓存
├── outputs/manga/.trash/          已删除作品的专属图片目录
├── outputs/manga/<project_id>/    原图、本地修订版与旧版成品
└── tests/                         绘图、会话、网页及工作流测试
```

## 常见问题

| 现象 | 建议按顺序检查 |
|---|---|
| 生成分镜时提示 JSON 错误 | 先点顶栏导演节点查看错误。若页面给出日志编号，在终端或 `data/logs/studio.log` 搜索该编号。模型可能返回不完整或多段分镜，原有分镜会保留。可尝试减少张数再生成。`POST /run/board` 的 303 只表示页面跳转。 |
| GPU 返回 401 | `health` 也要求鉴权。核对两端 `GPU_SERVER_API_KEY`，检查 Notebook 覆写输入框，重启读入旧值的服务。只有文本失败时查 `VENICE_API_KEY` 与文本服务地址。 |
| 502、隧道失效 | 检查运行时、模型和编号 4 的服务单元。隧道重建后同步新根地址，重启 Web，再运行 `health`。 |
| 显存不足或超时 | 先试单格。显存不足可选较小画幅后重新编译该格，缩短长提示词。等待太久可减少步数。健康检查和单格绘制的客户端超时参数分别为 15、180 秒。队列不会延长单格超时。 |
| 没有使用参考图 | 运行 `python -m comic_studio.cli chars`。核对角色名、同名覆盖、文件和权重。任一库外角色、默认多人权重为零或倍率为零都会影响自动引用。 |
| 不能导出或导出仍是旧图 | 检查每格是否已编译、有可读的保留图。选中缩略图后点「保留」，再重新排版。逐张模式会复用同名 JPEG 和 ZIP，保留旧版请提前另存。 |
| 中文缺字、气泡过长或长图过大 | 指定可读的中文字体 `FONT_PATH`，缩短对白。画布超过 8000 万像素时减小条漫宽度或 B5 页宽。 |
| 403 或 409 | 用本机地址刷新以获取新令牌，等绘制结束，再核对当前章节。避免多个进程同时写同一套存档。 |
