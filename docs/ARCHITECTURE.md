# 系统架构与二次开发

[返回首页](../README.md) · [操作手册](USER_GUIDE.md) · [配置与模板](CONFIGURATION.md)

系统面向本地单用户。Web 与 CLI 共享 Python 工作流和文件存档。网页主流程通过后台任务执行，CLI 同步调用业务模块。Colab 持有模型和推理锁，单次请求自带参数及所需图像，无需访问本机章节目录。

## 模块与调用关系

```mermaid
flowchart TD
  UI[浏览器 / Jinja / JS] --> W[web.py]
  CLI[cli.py] --> A[workflow.py]
  W --> A
  W --> E[editing.py]
  W --> Q[render_queue.py]
  Q --> R[renderer.py]
  CLI --> R
  W -->|本地排版| R
  A --> L[llm/writing.py 与 llm/storyboard.py]
  A --> C[drawing/compiler.py]
  C --> L
  L --> X[llm/client.py]
  X <--> API[LLM API]
  C --> P[drawing/prompts.py]
  R --> P
  R --> G[drawing/gpu_client.py]
  G <--> T[Cloudflared / Colab FastAPI]
  R --> B[drawing/layout.py]
  A --> S[session.py 与 storage.py]
  E --> S
  R --> S
  S --> H[chapters.py]
  S <--> D[(本地 JSON)]
```

下列路径相对 [comic_studio/](../comic_studio/)。三个 `__init__.py` 分别标识主包、`llm` 和 `drawing` 子包，仅含说明。

| 模块 | 主要职责 |
|---|---|
| `config.py` | 加载 Settings、StudioConfig，校验 YAML，解析尺度与档位，按需创建目录 |
| `web.py` | Flask 入口、Host 与令牌校验、页面上下文、图片读取、表单分发、队列提交和章节接口 |
| `cli.py` | argparse 子命令，直接调用业务模块，参数见[速查表](USER_GUIDE.md) |
| `jobs.py` | 维护后台任务与单格状态、取消信号和 SSE 订阅 |
| `workflow.py` | 编排策划、草稿、归档、拆镜和编译，选择正文来源与目标章节 |
| `characters.py` | 合并预设与作品卡，导入校验、参考图裁切和权重选择 |
| `editing.py` | 编辑文本、分镜、标签、气泡，导入修订版本并更新相关状态 |
| `recycle.py` | 计算回收站版本、核对永久删除范围并保护存档引用的图片 |
| `projects.py` | 书架索引、首次导入、作品切换和回收，提供原子 JSON 写入 |
| `storage.py` | 文件读写、工作区绑定、旧会话迁移及归档中断恢复 |
| `chapters.py` | 章节目录、键映射、文档转换、进度统计及文件名前缀 |
| `session.py` | 草稿快照、版本迁移与选片、重排、任务失效及拼页就绪判定 |
| `llm/client.py` | 模板替换、档位与尺度注入、温度、OpenAI SDK 调用。缺少 openai 包时用 requests |
| `llm/writing.py` | 拼接记忆，生成大纲、正文、标题和摘要 |
| `llm/storyboard.py` | 导演 JSON 解析校验、角色与景别规则、标签请求与清理 |
| `drawing/compiler.py` | 按画幅逐格生成任务，合并单格编译结果，设置推荐参考图与初始气泡 |
| `drawing/prompts.py` | 标签拆分、过滤、去重与正负画风组合 |
| `render_queue.py` | 单批次内存状态、取消信号、耗时和错误收集 |
| `renderer.py` | 解析覆盖参数、选取来源图、逐格保存 PNG 和版本、调用排版并登记成品 |
| `drawing/gpu_client.py` | 远端 HTTP、鉴权、Base64 编解码与超时 |
| `drawing/layout.py` | 画幅、字体、对白清理、气泡绘制、Webtoon 纵拼与 B5 版位 |

`templates/studio.html` 提供外壳、导航、未保存提示和删除确认。回收站使用 `trash.html`。书架使用 `shelf.html`，与设定页共用 `scale.html`。后续六页按顺序为 `project.html`、`cast.html`、`story.html`、`board.html`、`render.html`、`options.html`。其中 `plan.html`、`compile.html`、`layout.html` 是剧本、分镜、绘制页的子模板。`chapter_picker.html`、`generation.html`、`macros.html` 复用章节选择、绘图输入和表单。`static/pipeline.js` 提交异步任务、订阅事件并更新顶栏和详情面板。`static/workflow.js` 管理档位保存、预设填充、切章、预览与轮询，`static/studio.css` 定义样式。

## Agent 调用与存档

`workflow.py` 按用户提交的阶段读取存档并执行。各 Agent 通过大纲、正文、分镜和标签等结构化结果交接。下一阶段不会自动消费上一阶段的流式文本。模型、回复上限和温度见[阶段参数表](CONFIGURATION.md#agent-模型与参数)。

| 阶段 | 传入超时 | 输入、校验与写入 |
|---|---:|---|
| `plan` | 90 s | 根据出场文本匹配角色名，组装记忆，保存 `current_outline`、`current_cast` 和 `current_matched_cast` |
| `script` | 120 s | 读取记忆、篇幅和大纲或额外方向，允许跳过大纲。写入 `draft_script` 并激活草稿 |
| `archive` | 60 s | 摘要 Agent 读取已保存草稿。将正文和摘要写入作品章节，绑定草稿漫画工作区并清理草稿状态 |
| `board` | 150 s | 读取当前章正文、角色名、风格和镜头偏好。校验 1～24 格的网页请求并解析返回值，成功后替换 `storyboard`，清空原编译任务和选片缓存 |
| `compile` | 每次至少 60 s | `drawing/compiler.py` 逐格调用 `llm/storyboard.py`。单格异常后等待 1.5 s 再试一次。英文标签与附加词、画风、参考图策略在本地组合，写入 `manga_page` |
| `render` | 由 GPU 客户端控制 | `render_queue.py` 逐格调用 `renderer.py`，每次成功后将原图和版本信息加入 `panel_cache`。本地排版取各格采用版本 |

**记忆回流。** `build_long_memory` 依次加入作品名称、世界观、文风、相关角色类型与性格关系、所有归档摘要和最近若干章完整正文。没有匹配角色时提供全库。策划可调最近章数，编剧固定取最近一章。策划、编剧和归档统一调用 `chapters.next_number`，按现存最大章号加一编号，空作品从 1 开始。

导演解析按完整 JSON 值提取分镜，支持数组、常见包装字段和连续的分镜对象。首次解析失败后才尝试修正部分转义及尾逗号。多段候选数组会提示重新生成。只有数量和基本字段通过检查后才替换分镜。标签按格串行生成，整次编译返回后才保存任务。生成阶段的模板和用户消息分工见[变量表](CONFIGURATION.md)。

### 网页任务生命周期

```mermaid
sequenceDiagram
    participant UI as 浏览器
    participant API as Flask
    participant J as jobs.py
    participant W as 后台工作线程
    participant D as 本地存档
    UI->>API: POST /api/run/compile
    API->>J: 创建 queued 任务
    API->>W: 启动线程并传入表单快照
    API-->>UI: 202 与 job_id
    UI->>J: 经 Flask 订阅 SSE
    J-->>UI: snapshot
    loop 每格串行
        W->>J: 运行状态、文本增量和单格结果
        J-->>UI: status / token / item_update
    end
    alt 全部成功且未取消
        W->>D: 保存本次编译任务
        W->>J: done
    else 有失败或取消
        W->>J: error 或 cancelled
    end
    J-->>UI: 终态
```

- **提交与恢复**　`static/pipeline.js` 拦截六个阶段的表单。`web.py` 校验令牌、当前工作区和忙碌状态，文本任务交给 `_run_llm_job`，绘制交给 GPU 队列。普通 `/run/<op>` 路径保留，单格 `tune` 仍通过该路径入队。归档后的重新摘要走同步章节接口。
- **流式内容**　`llm/client.py` 在任务上下文中分开处理服务返回的 `reasoning_content`、`reasoning` 和正文，也能拆分跨片段的 `<think>` 标记。只将正文交给业务解析。详情的输入为最近一次记录的系统和用户消息，可能含完整正文。编译单格输出与最终组合的 `final_prompt` 有区别。
- **失败与重试**　网页批量编译遇到单格失败会继续处理后续格，但只在整批成功后提交结果。单格重试新建关联任务，在当前章节重新读取该格并合并到已有任务，其他未落盘行需另行编译。重编译会使受影响格的采用选择失效。CLI 编译遇错即退出。
- **任务和存档的寿命**　`jobs.py` 在进程内用锁保护状态，保留活动任务和最近 20 个结束任务。刷新页面可恢复当前作品的策划、编剧节点，另外三个节点还按章过滤。摘要不占顶栏节点。重启清空任务记录，存档继续保留。
- **取消**　取消信号通过 `Event` 传递，不能回滚已写入的数据或保证远端请求立即结束。请等任务停止再切换作品或章节，避免其他标签页和 CLI 并发写入。

## 存档结构

JSON 以 UTF-8 写入。`_save_json` 在目标目录写临时文件，完成后替换单个目标。会话读写受进程内 `RLock` 保护，多个文件没有统一数据库事务。不要同时启动多个写入进程。

### 漫画书架

`data/workspace.json` 的 `projects` 按顺序保存作品 ID，`active_project_id` 记录活动作品，空书架取 null。首次没有索引时会扫描已有作品目录。若无作品且旧故事存档存在，将该文件、旧会话和章节目录完整复制到临时目录，再发布为 `data/projects/legacy/`。旧文件保留，已建立索引的空书架不会重复导入。新作品使用 UUID 十六进制串。新图存入输出根下的作品子目录，旧版本沿用原路径。

网页表单携带 `project_id` 防止其他标签页切换作品后误写。队列绑定作品和章节，运行时拒绝新建、切换及删除任务所属作品。

### 回收站与恢复

- `projects.trashed_projects` 扫描 `data/trash/<project_id>/story_save.json`。`projects.restore` 按原 ID 将数据目录及存在的 `OUTPUT_DIR/.trash/<project_id>/` 移回原位，然后写入书架索引。目标已存在则拒绝恢复，移动或索引写入异常时回滚已移动的目录。仅在没有活动作品时自动激活。
- `storage.trashed_chapters` 扫描活动作品的 `deleted_chapters/<时间戳>/chapter.json`，时间戳是备份 ID。`storage.restore_chapter` 在锁内校验作品并重新计算章号。原号有定稿或同名漫画文件时，分配高于原号和现存最大定稿号的空闲编号，继续跳过已存在的文件。
- 恢复只更新定稿章号和漫画文档的身份、标题及更新时间。用独占创建模式写新漫画 JSON，不改图片路径及已有文件。缺少漫画备份时创建空工作区。定稿按章号排序，保留会话指针。原备份移至 `restored_chapters/<时间戳>/`，写入作品失败时将备份移回并撤销新建的漫画 JSON。
- 恢复请求与其他写操作互斥。绘制期间、跨作品恢复章节或目标冲突返回 409，找不到备份返回 404。 

### 永久删除

`recycle.listing` 用活动作品标识、作品备份目录时间信息和当前作品的章节备份 ID 列表计算 `revision`。网页先弹窗确认，再要求输入完整确认词。DELETE 需要当前进程的 CSRF 令牌和 JSON 请求体，包含 `project_id`（无活动作品时为 null）、`revision` 及 `confirmation`。确认词不符返回 400，目标不存在返回 404，列表过期、任务占用或无法安全核验存档返回 409。

- 单项只能从当前列表中选取。清空以该列表为边界，包括已删除作品的内部备份，不包括其他在架作品的已删除章节。
- 清理前扫描所有作品、回收目录、恢复快照和旧版会话、章节 JSON。检查 `panel_cache` 旧路径、`raw_path`、`page_path`、导出 `path` 及角色参考图路径。仍被其他记录引用的文件和 `data/refs/` 下的共享文件受保护。
- 章节仅清理该备份引用且位于本作品输出目录直属层的图片。作品只检查输出根下 `.trash/<project_id>/` 内的图片，同时核对移动前的路径。其他记录仍引用旧路径且文件已移走时，按原路径独占创建副本，保留回收目录中的共用原图。支持 PNG、JPEG 和 WebP。
- 完成核对后逐个移除符合条件的图片和备份 JSON，只移除空目录。此操作不是跨文件事务，发生 I/O 错误时可能已部分执行。

### 作品与会话

| 文件 | 字段与结构 |
|---|---|
| `data/projects/<project_id>/story_save.json` | `project_title`、`world_setting`、`style_guide`、`updated_at` 为文本。`characters` 为作品角色映射，`chapters` 为定稿数组 |
| 作品可选字段 | `content_scale`、`custom_scale`、`active_tone_level`、`temperatures`（阶段到数值）、`frame`、`render_defaults`（`steps`、`cfg`、`seed`、`ip_mult`） |
| `chapters[]` | `chapter_num` 为整数，`title`、`cast`、`outline`、`script`、`summary`、`saved_at` 为文本 |
| `data/projects/<project_id>/session_state.json` | `active_chapter_key` 指向漫画工作区。`current_outline`、`current_cast`、`current_matched_cast` 保存当前策划结果，匹配名单为数组 |
| 会话草稿与过渡字段 | `draft_title`、`draft_script`、`draft_outline`、`draft_cast`、`draft_archived`。归档期间临时写入 `pending_archive` |

### 归档章节编辑与删除

三个章节接口均接受 JSON 或表单，网页携带 `project_id` 校验当前作品。不存在的章号返回 404，作品已切换、写锁忙或绘制队列运行时返回 409。03 重新生成摘要时先提交未保存修改，再用 `writing.summarize_chapter` 读取最新定稿生成摘要，沿用作品尺度及摘要温度。

`storage.update_chapter` 在原记录上更新字段。改名同步已有章节 JSON 的 `title`，正文变化且已有分镜时标记 `board_stale`，保留漫画任务和版本。`storage.delete_chapter` 将定稿记录另存至作品目录 `deleted_chapters/<时间戳>/chapter.json`，将已存在的同章漫画 JSON 移入同一目录。删除当前章时会话切回 `draft`。其他章不重排，图片文件不移动。

### 独立工作区

`data/projects/<project_id>/comic_chapters/draft.json` 对应 `draft`、章号 0。归档使用 `ch_1.json`、`ch_2.json` 等，键必须为 `ch_` 加不含前导零的正整数。章节列表由草稿和作品定稿数组生成，标题取对应正文元数据。无文件时可先构造空文档，切换或保存时落盘。

| 章节字段 | 类型与含义 |
|---|---|
| `chapter_key`、`chapter_num`、`title`、`updated_at` | 字符串键、整数章号、标题、最后更新时间 |
| `storyboard` | 分镜对象数组，含 `id`、`title`、`characters`、`shot_type`、`use_default_outfit`、`bubble`。其余编辑字段见表单表，空白格可缺部分字段 |
| `manga_page` | 按 `panel_id` 排列的任务数组，字段见下文 |
| `panel_cache` | 字符串格号到版本对象的映射 |
| `exports` | 导出数组，每次追加 `path`、`layout`、`created_at`、`mode`，旧记录可缺 `mode` |
| `page_path` | 可选，当前有效成品路径，失效时移除，历史导出仍在 |
| `strip`、`bubble_mode` | 可选，前者保存 `layout`、`width`、`gap`、`border`、`slice_zip`、`slice_max_height`，后者保存对白方向 |
| `board_stale` | 可选，草稿或归档章节已有分镜且正文更新后置真，仅提示 |

任务包含 `panel_id`、`title`、`slot_label`、`width`、`height`、`characters`、`external_cast`、`shot_type`、`use_default_outfit`、`core_tags`、`final_prompt`、`negative_prompt`、`preset_name`、`recommended_ref_name`、`recommended_ref_path`、`recommended_ip_scale`、`bubble`、`bubble_style`、`bubble_corner`。可选 `manual_prompt`、`manual_negative` 表示手动覆盖。旧任务缺核心标签时，未手动覆盖且指定画风会要求重新编译。

以下示例只展示 `panel_cache` 的值。路径和时间均为占位符。

```json
{
  "1": {
    "active_version_id": "v1",
    "redo_requested": false,
    "versions": [
      {
        "version_id": "v1",
        "raw_path": "<原图绝对路径>",
        "seed": 123,
        "created_at": "<生成时间>",
        "status": "keep"
      }
    ]
  }
}
```

新版本 ID 为 UUID 十六进制串，旧单图迁移用 `v1`。`seed` 通常是整数，本地导入时为字符串「本地导入」。`status` 取 `keep`、`candidate`、`redo`。`active_version_id` 可为 null，导出仅取指向的版本。`redo_requested` 缺省时兼容检查旧版本的 `redo` 标记。没有任何可读版本也需重绘。

`load_session` 把章节的 `storyboard`、`manga_page` 映射成内存中的 `current_storyboard`、`current_manga_page`，从章号派生 `board_chapter`。保存时按 `chapters.FIELDS` 拆回章节文件和全局指针。重排按旧 ID 搬移任务和缓存，再连续编号。文件名中的格号是生成时的格号，查图应使用版本路径。

### 升级与归档恢复

1. 加载时先处理 `pending_archive`。若会话已有活动指针且没有旧漫画字段，直接沿用。否则依次尝试有效活动键、能对应定稿的 `board_chapter`、未归档且有草稿正文或显式章号 0 的草稿，最后取最大章号，无定稿则取草稿。
2. 将旧漫画字段写入目标章节后再精简会话。旧路径字符串或带 `raw_path` 的单图对象转为首个保留版本，缺种子用 -1，时间取文件修改时间，取不到写「未知」。旧 `page_path` 未登记时补进导出列表。独立章内旧缓存读取时也会转换，下次保存写回。
3. 目标已有不同且非空的漫画数据时保留目标，把迁入内容另存为带 `.legacy-时间戳.json` 后缀的文件。它不会自动进入章节选择器。旧草稿标记已归档且正文为空或与定稿一致时清理草稿字段，内容不一致则恢复为未归档。
4. 正常归档先检查目标章节文件不存在，写入待归档键，再保存含新定稿的作品。随后将草稿漫画内容写到新章、移除草稿文件、清理草稿快照并激活新章。中断重载时若作品已有该章则补完，已有目标文件不重复写入。作品尚无该章则撤掉待归档标记，保留草稿。

原图和成品不随归档改名。新原图及导入图以 `draft` 或 `ch1` 等为前缀，生成图结尾为 `_raw.png`，导入图为 `_edited.png`，长图或拼页文件名包含 `webtoon` 或 `b5` 与时间戳。备份要同时保留 JSON、参考图和输出目录。

## 异步绘制与排版

```mermaid
sequenceDiagram
  participant U as 浏览器
  participant W as Flask
  participant Q as 后台线程
  participant G as Colab
  participant D as 本地文件
  U->>W: POST /run/render 或 /run/tune
  W->>Q: 提交格号、章节键和参数
  W-->>U: 303 返回页面
  loop 每个待执行格
    Q->>Q: 检查取消信号和章节
    Q->>G: /txt2img 或 /img2img
    G-->>Q: PNG Base64、种子、块数
    Q->>D: 成功时追加原图与版本
    U->>W: GET /api/render/status
    W-->>U: 当前格、耗时、结果和错误
  end
  opt 允许拼页且未取消、无错误、各格就绪
    Q->>D: Pillow 导出并登记成品
  end
```

- Web 用非阻塞锁互斥提交与切章。队列只容纳一个批次，守护线程逐格同步请求，不在网络请求期间占用状态锁。单格异常会记录并继续。取消通过 `Event` 阻止下一格。重启丢失内存批次，成功落盘的版本仍在。
- 05 正常运行时约每 750 ms 查询状态，失败约 2 秒后重试。完成数变化时获取绘制页 HTML 更新缩略条，结束时刷新输出。01 页面可见时每 3 秒刷新章节摘要。
- `page_ready` 要求任务非空，存在分镜时两组 ID 相同，每格都有存在于磁盘的采用图。Webtoon 先画气泡再等比纵拼，B5 先按版位裁切再画气泡。两者画布上限均为 8000 万像素。气泡按文字和安全范围适配，清理后超过 600 字或放不下时会报错。

### 导出文件与记录

`renderer.export_dir` 将成品放到 `data/projects/<project_id>/exports/<chapter_key>/`。05 首次显示 `panels`，未传版式时后端复用章节 `strip`，缺省取 `webtoon`。旧版图片仍按记录路径访问。

| 版式 | 文件与记录 |
|---|---|
| `panels` | 逐张按原尺寸绘制对白，写入 `01.jpg` 等和 `<chapter_key>_panels.zip`。`path` 指向首张，记录 `panels_dir`，清除 `page_path`。重导出会复用同名文件，记录数不等于独立备份数 |
| `webtoon` | 先生成完整 PNG。可在格间切成 JPEG，写入同名加 `_slices` 的目录与 ZIP，记录 `slices_dir`。单格不拆分 |
| `b5` | 按版位生成 PNG |

两种打包方式都记录 `zip_path`、`zip_name` 和 `slice_count`。作品回收目录若含非 JSON 成品，永久删除时可能触发安全检查并被拒绝。

## 本地 HTTP 接口

根地址 `http://127.0.0.1:7860`。只接受 Host 为 `localhost` 或 `127.0.0.1` 的请求。所有 POST、PUT 和 DELETE 需当前进程的表单 `token` 或 `X-CSRF-Token` 请求头，JSON 请求使用头。校验失败返回 403。整个请求上限 20 MiB。

| 方法与路径 | 请求 | 正常响应 |
|---|---|---|
| GET `/` | `tab` 可为 `trash`、`shelf`、`project`、`cast`、`story`、`board`、`render`、`options`，默认 `project`。可传 `panel`、`preview` | HTML，别名 `plan`、`compile`、`layout` 分别转到剧本、分镜、绘制页 |
| GET `/static/<path:filename>` | 静态文件相对名 | CSS 或 JS 等静态文件 |
| GET `/image/<kind>/<key>` | `cast` 加角色名，`panel` 加格号，`page` 惯用 `latest`，`export` 和 `export_zip` 加从 0 起的导出索引 | 文件流。单格可传 `version`，`thumb=1` 返回最大 160×180 的 JPEG 缩略图 |
| GET `/api/trash` | 无 | `active_project_id`、已删除作品 `projects` 和当前作品已删除章节 `chapters`，另有清理确认用的 `revision`。章节含 `backup_id`、`chapter_num`、`restore_num` 等字段 |
| DELETE `/api/trash/projects/<item_id>` | 作品 ID，`confirmation` 填 `永久删除` | `deleted`、`removed_images`、`retained_images` 分别统计条目、清理图片和保留的候选图片数 |
| DELETE `/api/trash/chapters/<item_id>` | 章节备份 ID，`confirmation` 填 `永久删除` | 同上 |
| DELETE `/api/trash` | 清空当前页面范围，`confirmation` 填 `清空回收站` | 同上 |
| POST `/api/trash/projects/<item_id>/restore` | `item_id` 为原作品 ID | `project_id`、`title`、`message` |
| POST `/api/trash/chapters/<item_id>/restore` | `item_id` 为备份 ID，JSON 或表单必传 `project_id` | `original_num`、`chapter_num`、`chapter_key`、`title`、`message` |
| GET `/api/projects` | 无 | `active_project_id` 和 `projects` 数组，含 `project_id`、`title`、`world_setting` 摘要、`content_scale`、`scale_name`、`chapter_count`、`updated_at`、`cover`（null）、`active` |
| POST `/api/projects` | 表单或 JSON 的 `title`、`world_setting`、`style_guide`、`content_scale`，自定义时另传 `custom_scale` | 自动激活并返回 `project_id`、作品 `project`、合并章节的 `session`、章节摘要 `chapters` |
| POST `/api/projects/switch` | 表单或 JSON 的 `project_id` | 同新建，绘制期间返回 409 |
| DELETE `/api/projects/<project_id>` | 请求头带令牌 | 移入本地回收目录，返回更新后的书架列表 |
| PUT `/api/chapters/<int:chapter_num>` | `title`、`text`、`summary` 至少一项，传入项必须为非空字符串 | `chapter_num`、`title`、`text`、`summary`，正文存入 `script` |
| POST `/api/chapters/<int:chapter_num>/resummarize` | 使用当前作品已保存的该章正文 | 同更新，生成失败或空结果返回 502，保留原摘要 |
| DELETE `/api/chapters/<int:chapter_num>` | 目标章号来自路径 | `deleted` 为已删除章号，`active_chapter_key` 为删除后的漫画工作区 |
| GET `/api/comic/chapters` | 无 | `project_id`、`active_chapter_key` 和 `chapters` 摘要数组 |
| POST `/api/comic/switch` | 表单或 JSON 的 `chapter_key` | 完整章节文档。无效键 400，忙时 409，错误体含 `error` |
| GET `/api/render/status` | 无 | 下述队列快照 |
| POST `/api/render/cancel` | 表单可传 `chapter_key` | 取消请求后的快照，章节不匹配返回 409 |
| POST `/api/run/<op>` | `plan`、`script`、`archive`、`board`、`compile`、`render` 的同名表单字段见下表 | 202 返回 `job_id`、`stage`。参数错误 400，忙碌或工作区冲突 409 |
| GET `/api/jobs/current` | 可传 `project_id`、`chapter_key` | `project_id`、`chapter_key`、`stages`、`active_job_id` |
| GET `/api/jobs/<job_id>/stream` | EventSource 连接 | SSE 快照、状态、文本增量与分格事件，空闲约 15 秒发送心跳 |
| POST `/api/jobs/<job_id>/cancel` | 任务 ID | `ok`、`job_id`，找不到任务返回 404 |
| POST `/api/jobs/<job_id>/retry_item` | 编译任务，表单或 JSON 传 `panel_id`，可选 `note` | 202 返回 `ok`、新 `job_id`、`panel_id` |
| POST `/api/open_export_dir` | 表单或 JSON 传 `project_id` 和 `chapter_num` 或 `chapter_key`，未指定章节取草稿 | `ok`、`path`，创建目录，Windows 还会打开目录 |
| POST `/run/<op>` | 表单操作见下表，`tab` 控制返回页 | 通常 303 重定向并用 flash 显示结果或错误，任务忙或章节已切换返回 409 |

非角色图片可带 `chapter_key`，与当前章不同返回 409。`page` 与 `export` 可传 `download=1`，`export_zip` 直接下载。图片须位于允许的参考图、输出或作品目录，文件不存在或越界返回 404。

- 章节摘要包含 `chapter_key`、`chapter_num`、`title`、`storyboard_count`、`compiled_count`、`drawn_count`、`keep_count`、`has_export`、`export_count`、`updated_at`。出图数检查任一版本文件，保留数统计非空采用指针，导出数按记录统计。
- 队列快照包含 `running`、`job_id`、`task_id`、`current_panel`、`completed`、`total`、`results`、`errors`、`cancelled`、`elapsed`。提交后另有 `project_id` 与 `chapter_key`。`elapsed` 表示当前格已用秒数。`results` 每项含 `panel`、`seconds`、`error`，完成数含失败项。

### 工作台错误日志

通过 `python -m comic_studio.web` 启动时，表单操作的异常会在终端和 `data/logs/studio.log` 留下日志编号、操作、异常类型和代码位置。分镜解析失败还会记录目标张数及校验原因。操作日志不记录正文、完整模型回复或接口密钥。文件按 1 MiB 轮换，保留 3 份旧日志。目录不可写时仍有终端日志。页面 303 表示表单处理后跳转，不能据此判断生成成功。

### 表单操作

下表首列替换 `/run/<op>` 中的 `<op>`。04、05 表单带 `chapter_key` 防止旧页面误写。复选框以字段存在表示选中，上传使用 multipart。表中列的是业务字段，含可选项。

| op | 业务字段及行为 |
|---|---|
| `init` | `title`、`world`、`style`、`content_scale`、`custom_scale` |
| `upload` | `name`、`picture` 文件，补充缺失的预设参考图 |
| `tone` | `tone_level`。优先接受 JSON 响应时返回 `{"saved":true}`，无效档位返回 400 与 `{"saved":false}` |
| `plan` | `idea`、可重复 `cast`、`tone`、`recent` |
| `edit_outline` | `text` |
| `script` | `direction`、`length`、`title`、`no_outline` |
| `edit_script` | `title`、`text` |
| `archive` | 使用已保存草稿，无额外字段 |
| `edit_summary` | `chapter`、`text` |
| `board` | `count`、`style`、`focus` |
| `reorder` | `panel`、`action` 取 `up`、`down`、`insert`、`delete`。删除还需 `confirmed=yes` |
| `edit_scene` | `panel`、`characters`、`shot_type`、`title`、`erotic_focus`、`pose_and_expression`、`camera_and_lighting`、`background`、`outfit_note`、`outfit`、`bubble`、`extra_tags`、可重复 `extra_presets` |
| `compile` | `panel`（0 为全部）、`note` |
| `edit_tags` | `panel`、`tags` |
| `edit_prompt` | `panel`、`final_prompt`、`reset`，也支持 `negative_prompt` |
| `render` | `panel`、`style`、`steps`、`cfg`、`seed`、`ip_mult`、`mode`、`skip`。批量按钮发送 `all_panels` 或 `redo_panels` |
| `version` | `panel`、`version_id`、`status` |
| `tune` | `panel`、`final_prompt`、`negative_prompt`、`tune_action`。`save` 只保存，`render` 还可带 `steps`、`cfg`、`seed`、`ip_scale`、`img2img`、`version_id`、`strength` |
| `replace_image` | `panel`、`picture` 文件 |
| `bubble` | `panel`、`bubble`、`corner`、`shape`，位置与样式枚举见 `editing.py` |
| `layout` | `mode`、`layout`（`panels`、`webtoon` 或 `b5`）、`width`、`gap`、`border`、`slice_zip`、`slice_max_height` |
| `options` | `plan`、`script`、`archive`、`board`、`compile` 五个温度，另有 `frame`、`steps`、`cfg`、`seed`、`ip_mult` |

## Colab GPU 接口与编码

[Notebook](../colab_gpu_server.ipynb) 编号 4 的服务单元默认监听远端回环地址端口 8000，由 Cloudflared 转发。下表三条业务接口均校验 `X-API-Key`，失败返回 401 和 `{"detail":"Invalid X-API-Key"}`。POST 使用 JSON，图片字段是纯 Base64 字符串。

| 方法与路径 | 请求 | 成功响应 |
|---|---|---|
| GET `/health` | 无请求体 | `status` 为 `ok`、`gpu` 为设备名或 `none`、`vram_allocated_gb` 为已分配显存数值 |
| POST `/txt2img` | 公共字段，另有整数 `width`、`height`，均默认 1024 | `image_b64`（PNG）、`seed`（实际整数种子）、`prompt_chunks`（块数） |
| POST `/img2img` | 公共字段，必填 `init_image_b64`，另有 `strength` 默认 0.55 | 同上 |

公共字段为必填字符串 `prompt`，可选 `negative_prompt`（空串）、`steps`（28）、`cfg`（5.5）、`seed`（-1 随机）、`ip_image_b64`（空值）、`ip_scale`（0.0）。这些是远端模型默认值。网页精修默认传 0.45，生成 CFG 取本地参数。客户端将成功响应解码成 PNG 字节、种子和块数。

**长提示词**　两个 SDXL 分词器分别处理正负文本，每 75 个内容 token 切块。四组补空块到相同块数，再逐块加 BOS、EOS 和填充到 77 位。每块拼接两个文本编码器倒数第二层的特征，再沿序列维拼接各块。正负 pooled embedding 分别取第二编码器的首块输出。长文本仍会增加显存与耗时。

**共享显存**　先建立半精度 SDXL 文生图管线，加载权重为 0.75 的 `geminicat` LoRA，挂载 ViT-H 和 IP-Adapter，再用 `StableDiffusionXLImg2ImgPipeline(**pipe.components)` 复用组件。`gpu_lock` 串行保护推理。无有效参考输入时用黑色占位图并把参考权重设为 0。推理结束清理临时嵌入并回收缓存，常驻模型继续供下一请求使用。
