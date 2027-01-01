# 配置与提示词定制

[返回首页](../README.md) · [操作手册](USER_GUIDE.md) · [架构说明](ARCHITECTURE.md)

| 想改什么 | 入口 | 生效时间 |
|---|---|---|
| 服务、密钥、输出和字体 | 根目录 `.env` 或进程环境 | 启动时读取，环境已有值优先 |
| 跨作品预设和默认值 | [config/studio.yaml](../config/studio.yaml) | 重启 Web 或下次启动 CLI |
| 模型系统提示词 | [prompts/](../prompts/) | 对应阶段下次读取模板时 |
| 当前作品参数 | 网页 03、06 | 保存到作品，影响后续操作 |
| 单格提示词、版本和版式 | 网页 04、05 | 按章节保存，临时绘制参数除外 |

## 环境变量

以下为 [config.py](../comic_studio/config.py) 的内建默认值，与本机私有文件无关。用 [.env.example](../.env.example) 建立本机配置。需要沿用默认模型或地址时，可省略对应行，显式空字符串会覆盖这两项默认值。

| 变量 | 必填性 | 未设置时 | 说明 |
|---|---|---|---|
| `VENICE_API_KEY` | 调用文本服务必填 | 空 | OpenAI 兼容服务密钥 |
| `VENICE_BASE_URL` | 可选 | `https://api.venice.ai/api/v1` | API 根地址，客户端负责聊天补全路径 |
| `VENICE_MODEL` | 可选 | `venice-uncensored` | 请求未指定阶段模型时的后备值 |
| `GPU_SERVER_URL` | GPU 调用必填 | 空 | 当前隧道根地址，自动去掉末尾斜杠 |
| `GPU_SERVER_API_KEY` | 配套 Notebook 必填 | 空 | 客户端非空时发送 `X-API-Key`，服务端包括健康检查均校验 |
| `STORY_SAVE_PATH` | 可选 | `data/story_save.json` | 首次迁移时读取的旧作品文件 |
| `OUTPUT_DIR` | 可选 | `outputs/manga` | 按作品存放原图、导入图，兼容旧成品 |
| `FONT_PATH` | 可选 | 空 | 优先使用的字体文件，建议绝对路径。未找到时查系统候选字体，再退回 Pillow 默认字体 |

旧存档和输出路径可用绝对路径或项目根相对路径。新作品统一写入 `data/projects/<project_id>/`，新图写入 `OUTPUT_DIR` 下的作品子目录。`data/refs/` 在作品之间共享。移动输出目录也不会重写旧版本路径，新成品另存于 `data/projects/<project_id>/exports/<chapter_key>/`。

Colab 单独使用 `GPU_SERVER_API_KEY` 和下载模型时可能需要的 `CIVITAI_API_KEY`。对应 `GPU_SERVER_API_KEY_OVERRIDE`、`CIVITAI_API_KEY_OVERRIDE` 非空时优先，否则尝试读取 Secrets，读取异常时回退到远端环境变量。不要将真实值写入共享文档或 Notebook。

## Agent 模型与参数

[文本客户端](../comic_studio/llm/client.py)按阶段补齐模型与请求上限。显式请求参数优先，其次是 `STAGE_DEFAULTS`。只有没有可用模型标识时才回退到 `VENICE_MODEL`。06 的模型配置值不能代表每次调用，查看任务详情可核对实际请求。

| 阶段 | 代码指定的模型 | `max_tokens` | 缺省温度 |
|---|---|---:|---:|
| 策划 `plan` | `obliteratus-kimi-k3-1-pro` | 4000 | 0.8 |
| 编剧 `script` | `obliteratus-kimi-k3-1-pro` | 8000 | 0.8 |
| 摘要 `archive` | `deepseek-v4-1-flash-1214-unrestricted` | 1500 | 0.3 |
| 导演 `board` | `deepseek-v4-1-flash-1214-unrestricted` | 16000 | 0.35 |
| 标签 `compile` | `deepseek-v4-1-flash-1214-unrestricted` | 4000 | 0.3 |

06 保存的作品 `temperatures` 按阶段覆盖温度。`max_tokens` 限制单次回复，分镜数量由 04 的数量框控制，绘图步数由绘制参数控制。切换文本服务前请确认能接受表中的模型标识。

## studio.yaml 字段

以下按读取器和调用代码说明支持的字段。表中的示例值仅演示格式，实际取值以本机配置和作品覆盖项为准。

读取器按 UTF-8（允许 BOM）解析 YAML。顶层只接受下列字段，固定结构的节必须键名完整，不能任意增加键。`roster`、`extra_tags`、`focus_presets`、`content_scales` 缺省为空映射，`tone_levels` 缺省为空映射，`active_tone_level` 缺省为空字符串。`story` 可整节缺省。其余顶层项必须存在。空映射用 `{}`，空文字用 `""`，布尔值不能代替数字。

### 画风与标签组合

| 字段 | 作用 |
|---|---|
| `active_style` | 必须对应 `styles` 中的键 |
| `styles` | 按画风键组织，每个键对应一套画风字段 |
| `styles` 下的 `name` | 必填显示名。其余字段也都用字符串 |
| `lineart`、`coloring`、`colors`、`details`、`lighting` | 依次描述线稿、上色、色彩、细节、光照，至少一个非空 |
| `quality_prefix` | 所有自动组合正向词共用的开头 |
| `negative_prompt` 与画风内 `negative` | 全局负向词和可选的画风负向词 |
| `extra_tags` | 顶层映射，复选框名称对应英文标签串。04 保存所选键，编译时按键查值 |

自动正向词依次合并全局质量词、核心标签和上述五个画风字段。核心标签由模型输出、该格手填 `extra_tags`、所选 `extra_presets` 对应文本组成。自动组合会按中英文逗号、分号和换行拆分，去掉首尾引号、含基本汉字的标签，忽略大小写去重并保留首次写法。

编译时保存默认画风组合结果。渲染时有 `core_tags` 会按本次画风重新组合，`manual_prompt`、`manual_negative` 分别让手动保存的正负词优先。修改标签预设后，已有核心标签需重编译才会更新。下面是**合并进对应映射**的示例，请勿重复声明顶层键。

```yaml
styles:
  soft_light:
    name: "柔光插画"
    coloring: "soft shading"
    lighting: "diffused light"
    negative: ""
extra_tags:
  暖色逆光: "backlighting, warm light"
focus_presets:
  从远到近: "先交代环境，再用近景呈现人物反应。"
```

### 内容尺度与叙事张力

| 字段 | 规则 |
|---|---|
| `content_scales` | 每个非空字符串键对应且仅包含非空 `name` 和 `description`。`custom` 保留给自定义输入 |
| `active_tone_level` | 非空值必须存在于 `tone_levels`，作品保存的有效档位优先 |
| `tone_levels` | 每项以非空字符串为键，`name` 为显示名称，缺省或空时显示键名 |
| `planner_rule` | 策划阶段规则 |
| `scriptwriter_rule` | 正文阶段规则 |
| `director_rule` | 分镜构图和镜头规则 |
| `compiler_rule` | 标签编译阶段规则 |

作品首次保存尺度时记录 `content_scale`。预设保存键，网页显示名称，五个阶段都把解析出的描述追加到用户消息。自定义尺度保存正文并标记 `custom_scale` 为真。旧自由文本或找不到的预设键按自定义文本处理。**保持键稳定**，修改预设描述会影响引用该键的后续调用。张力档位则可随时切换，每条规则可省略或留空。

```yaml
content_scales:
  general:
    name: "通用"
    description: "以日常交流和环境细节为主。"
tone_levels:
  calm:
    name: "舒缓"
    planner_rule: "围绕一个小目标组织章节。"
    scriptwriter_rule: "对白简短，节奏舒缓。"
    director_rule: "以稳定机位交代空间关系。"
    compiler_rule: "突出柔和光照。"
```

### 角色预设与参考图

`roster` 是角色名到卡片的映射，允许空库。卡片字段均可选，除裁切比例外均为文本。同名作品卡优先，只有性格和关系在缺失或留空时分别读取共享预设。两处都未填写时按空字符串处理。共享值在读取时合并，不复制到作品存档。YAML 顶层的 `characters` 保存权重。

| 卡片字段 | 用途 |
|---|---|
| `type` | 角色类型，进入写作记忆 |
| `persona`、`relation` | 性格和关系或当前状态，供策划、编剧参考 |
| `tags` | 英文外貌标签，供编译器参考 |
| `outfit` | 使用默认服装时提供给标签模型 |
| `ref_image` | 只写 `data/refs/` 下的文件名，不写目录。无图可省略 |
| `crop_left` | 严格大于 0 且小于 1，保留左侧宽度比例。共享预设绘制时按需裁切，缓存到 `data/refs/.cache/`，保留源文件 |

```yaml
roster:
  信使:
    type: "常驻主角"
    persona: "沉着，善于观察"
    relation: "邮局的新同事"
    tags: "short hair, brown eyes"
    outfit: "blue jacket"
    ref_image: "messenger.png"
    crop_left: 0.38
```

| `characters` 字段 | 示例值 | 自动计算条件 |
|---|---:|---|
| `default_outfit` | 0.40 | 单人且使用默认服装 |
| `custom_outfit` | 0.32 | 单人且取消默认服装 |
| `multi` | 0.0 | 多人同框，最多一张参考图 |

三项均为非负有限数。自动权重是基础权重乘 `ip_mult`，四舍五入到两位小数。编译按角色顺序取首个配置了参考路径的角色，缺文件时不会改选下一位。含库外角色时整格禁用参考图。单格显式 `ip_scale` 可取代自动权重，但仍需可用文件。CLI `add-char --crop-left` 在导入时就裁图，与预设延迟裁切不同。

### 故事与镜头

| `story` 字段 | 示例值 | 含义 |
|---|---|---|
| `chapter_length` | `1500~2200字` | 目标篇幅文本，不是硬性输出限制 |
| `recent` | 1 | 策划附带的最近完整正文数，非负整数。0 仍保留摘要，编剧固定取最近一章 |
| `num_scenes` | 4 | 默认分镜数，正整数。网页生成限制为 1～24 |
| `director_style` | 强画面张力与角色互动 | 导演风格文本。整节缺省时为空，导演收到空值时使用内建风格 |
| `character_type` | 常驻主角 | CLI 新增角色的默认类型 |
| `seed_offset` | 13 | 非负整数，常规绘制时每格种子偏移步长 |

`focus_presets` 位于**顶层**，键和值都是非空文本。选择名称会把完整描述填入 04 输入框。提交字段为 `focus`，经 `focus_hint` 加入导演用户消息。缺少该配置时仍可自由输入。

### 生成与排版

| `generation` 字段 | 示例值 | 说明 |
|---|---:|---|
| `steps` | 28 | 正整数，采样步数 |
| `cfg` | 4.8 | 非负引导系数 |
| `seed` | -1 | 整数，-1 随机，否则使用基础种子加格号乘 `story.seed_offset`。单格微调使用实际种子 |
| `ip_mult` | 1.0 | 非负参考图倍率 |

06 保存的 `render_defaults` 覆盖网页绘制默认值。CLI 参数默认取 YAML。作品 `frame` 供编译使用，可选 `portrait` 768×1024（缺省）、`tall` 768×1344、`square` 1024×1024、`wide` 1216×768。画幅与五项温度保存在作品中，不要添加到 YAML 的 `generation`。

| `layout` 字段 | 示例值 | 说明 |
|---|---:|---|
| `mode` | `vertical` | 默认对白方向，可用 `horizontal` 或 `none` |
| `page_w` | 1600 | B5 页宽，正整数 |
| `margin_x`、`margin_y` | 52、56 | B5 左右、上下页边距 |
| `col_gutter`、`row_gutter` | 24、40 | B5 列间距、行间距 |
| `border_w` | 5 | 两种版式共用。打开黑框时至少绘制 1 px |

尺寸单位为像素，边距、间距和边框宽度是非负整数。页宽扣除两侧水平边距和列间距后至少剩 2 px。Webtoon 默认宽 1080、间距 72、无边框。版式 `layout`（`panels`、`webtoon`、`b5`）、条漫宽度 `width`、间距 `gap`、边框 `border`、切片开关 `slice_zip` 和目标高度 `slice_max_height`由 05 导出时保存到章节 `strip`，不属于 YAML 的 `layout`。

## 提示词模板变量

表中第二列列出调用方提供的变量，模板可按需引用，第三列为运行时另行提供的阶段规则。表中前四个阶段还可以写 `{tone_rule}`（本阶段规则）、`{tone_level}`（键）、`{tone_name}`（显示名）。

| 文件 | 可用占位符 | 可用阶段规则 | 用户消息主要输入 |
|---|---|---|---|
| [planner.txt](../prompts/planner.txt) | `{memory_context}`、`{next_ch_num}` | `{planner_rule}` | 章号、角色、基调、构想 |
| [scriptwriter.txt](../prompts/scriptwriter.txt) | `{memory_context}`、`{known_names}` | `{scriptwriter_rule}` | 章号、篇幅、大纲、额外要求 |
| [director.txt](../prompts/director.txt) | `{known_names}`、`{num_scenes}`、`{director_style}` | `{director_rule}` | 格数、镜头偏好、正文 |
| [tag_compiler.txt](../prompts/tag_compiler.txt) | `{crop_rule}` | `{compiler_rule}` | 画幅、角色参考、单格 JSON、补充要求 |
| [summarizer.txt](../prompts/summarizer.txt) | 无，原文读取 | 无 | 待归档正文 |

`memory_context` 包含设定、相关人物、历史摘要和近期正文。`next_ch_num` 为现有最大章号加一，无章节时为 1，删除中间章节不会改变其余章号，`known_names` 为合并角色名列表文本。`crop_rule` 根据景别调整可见服饰要求。

- [llm/client.py](../comic_studio/llm/client.py) 对命名变量做单次替换，未知变量保留原样，多传参数忽略，插入值不会被二次解析。拼错变量可能原样发给模型，请核对上表。
- 在支持替换的模板里，`{{`、`}}` 各输出一个字面花括号。例如 `{{"characters": [], "bubble": ""}}` 渲染为 `{"characters": [], "bubble": ""}`。嵌套 JSON 注意连续右括号。摘要模板不经过此步骤。
- 非空档位规则在模板没有引用对应规则字段或 `{tone_rule}` 时自动追加到系统消息末尾。只引用档位名称仍会追加规则。内容尺度独立加入用户消息。
- 保持导演输出为指定数量的非空对象数组，`characters` 用字符串数组，`bubble` 用文本。标签阶段应返回英文标签串，以便本地组合。
