from __future__ import annotations
import re
from typing import Any
from ..characters import character_roster
from ..chapters import next_number
from . import client


def build_long_memory(
    project: dict[str, Any],
    cast_names: list[str] | None = None,
    recent_full_chapters: int = 1,
) -> str:
    """Build layered memory context: world + cast roster + chapter summaries + recent full scripts."""
    blocks = [
        f"【作品名称】：{project.get('project_title', '')}",
        f"【世界观设定】：{project.get('world_setting', '')}",
        f"【整体文风】：{project.get('style_guide', '')}",
    ]

    chars = character_roster(project)
    if chars:
        char_lines = []
        for cname, cinfo in chars.items():
            if not cast_names or cname in cast_names:
                char_lines.append(
                    f"- {cname}（{cinfo.get('type', '')}）｜性格：{cinfo.get('persona', '')}｜关系/状态：{cinfo.get('relation', '')}"
                )
        if char_lines:
            blocks.append("【本幕相关角色档案】：\n" + "\n".join(char_lines))

    chapters = project.get("chapters", [])
    if chapters:
        summary_lines = [
            f"第{ch['chapter_num']}章《{ch['title']}》：{ch.get('summary', '（暂无摘要）')}" for ch in chapters
        ]
        blocks.append("【前情提要与伏笔（长期记忆）】：\n" + "\n".join(summary_lines))

        if recent_full_chapters > 0:
            recent = chapters[-recent_full_chapters:]
            recent_text = "\n\n---\n\n".join(
                [
                    f"第{ch['chapter_num']}章《{ch['title']}》正文：\n{ch.get('script', '')}"
                    for ch in recent
                ]
            )
            blocks.append(f"【最近章节完整正文（短期衔接）】：\n{recent_text}")

    return "\n\n".join(blocks)


def plan_chapter(
    project: dict[str, Any],
    idea: str,
    cast: str = "",
    tone: str = "",
    recent_full_chapters: int = 1,
    job_ctx=None,
) -> dict[str, Any]:
    next_ch_num = next_number(project)
    known_names = list(character_roster(project).keys())
    matched_cast = [n for n in known_names if n and n in cast]
    memory_context = build_long_memory(
        project,
        cast_names=matched_cast if matched_cast else None,
        recent_full_chapters=recent_full_chapters,
    )
    system_prompt = client.render_template(
        project,
        "planner",
        memory_context=memory_context,
        next_ch_num=next_ch_num,
    )
    user_prompt = (
        f"【准备策划】：第 {next_ch_num} 章\n"
        f"【指定出场/新角色】：{cast.strip() or '自由安排'}\n"
        f"【章节基调】：{tone.strip() or '按脑洞推进'}\n"
        f"【作者脑洞】：{idea.strip()}"
    )
    outline = client.generate(project, "plan", system_prompt, user_prompt, timeout=90.0, job_ctx=job_ctx)
    return {
        "chapter_num": next_ch_num,
        "cast": cast.strip(),
        "matched_cast": matched_cast,
        "outline": outline,
    }


def write_script(
    project: dict[str, Any],
    outline: str = "",
    extra_direction: str = "",
    target_length: str = "1500~2200字",
    manual_title: str = "",
    matched_cast: list[str] | None = None,
    job_ctx=None,
) -> dict[str, Any]:
    if not outline.strip() and not extra_direction.strip():
        raise ValueError("请先生成章节大纲，或通过 --direction 传入写作要求。")

    next_ch_num = next_number(project)
    known_names = "、".join(character_roster(project).keys()) or "（暂无）"
    memory_context = build_long_memory(
        project,
        cast_names=matched_cast or None,
        recent_full_chapters=1,
    )
    system_prompt = client.render_template(
        project,
        "scriptwriter",
        memory_context=memory_context,
        known_names=known_names,
    )
    parts = [f"【执笔任务】：撰写第 {next_ch_num} 章正文", f"【目标篇幅】：{target_length}"]
    if outline.strip():
        parts.append(f"【基于以下大纲展开】：\n{outline.strip()}")
    if extra_direction.strip():
        parts.append(f"【额外微调要求】：{extra_direction.strip()}")

    script = client.generate(project, "script", system_prompt, "\n\n".join(parts), timeout=120.0, job_ctx=job_ctx)

    if manual_title.strip():
        title = manual_title.strip()
    else:
        m = re.search(r"《([^》]{1,24})》", outline + "\n" + script[:200])
        title = m.group(1) if m else f"第{next_ch_num}章"

    return {"chapter_num": next_ch_num, "title": title, "script": script}


def summarize_chapter(script: str, project=None, job_ctx=None) -> str:
    system_prompt = client.load_template("summarizer")
    return client.generate(project or {}, "archive", system_prompt, script, timeout=60.0, job_ctx=job_ctx)
