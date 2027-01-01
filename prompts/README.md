# Prompt 模板说明

仓库只包含中性示例模板（`*.example.txt`），实际运行时程序会读取同目录下的同名 `.txt` 文件。

## 快速启用

在项目根目录 PowerShell 中执行：

```powershell
Get-ChildItem prompts\*.example.txt | ForEach-Object {
    $target = $_.FullName -replace '\.example\.txt$', '.txt'
    if (-not (Test-Path $target)) { Copy-Item $_.FullName $target }
}
```

## 模板与占位符

修改自定义模板时，请保留对应的 `{占位符}`（`director.txt` 的 JSON 示例中使用 `{{` 和 `}}` 转义花括号）：

| 文件 | 用途 | 占位符 |
|---|---|---|
| `planner.txt` | 章节策划与大纲 | `{memory_context}`、`{next_ch_num}` |
| `scriptwriter.txt` | 章节正文写作 | `{memory_context}`、`{known_names}` |
| `summarizer.txt` | 归档章节摘要 | 无 |
| `director.txt` | 分镜拆解（JSON） | `{known_names}`、`{director_style}`、`{num_scenes}` |
| `tag_compiler.txt` | Danbooru 标签编译 | `{crop_rule}` |

实际的 `prompts/*.txt` 已被 `.gitignore` 忽略，你可以自由修改它们而不会提交到 Git。
