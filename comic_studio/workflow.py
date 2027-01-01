"""Story operations shared by the CLI and local web studio."""
from datetime import datetime

from . import chapters, session as progress, storage
from .llm import writing, storyboard as directing
from .drawing.compiler import compile_manga_page


def plan(*, idea, cast, tone, recent, job_ctx=None):
    p = storage.load_story()
    res = writing.plan_chapter(
        p,
        idea=idea,
        cast=cast,
        tone=tone,
        recent_full_chapters=recent,
        job_ctx=job_ctx,
    )
    if job_ctx is not None:
        job_ctx.check_cancelled()
    session = storage.load_session()
    progress.set_outline(session, res)
    storage.save_session(session)
    return res["outline"]


def script(*, no_outline, direction, length, title, job_ctx=None):
    p = storage.load_story()
    session = storage.load_session()
    outline = "" if no_outline else session.get("current_outline", "")
    res = writing.write_script(
        p,
        outline=outline,
        extra_direction=direction,
        target_length=length,
        manual_title=title,
        matched_cast=session.get("current_matched_cast"),
        job_ctx=job_ctx,
    )
    if job_ctx is not None:
        job_ctx.check_cancelled()
    session = storage.for_chapter(session, "draft")
    progress.set_draft(session, res, outline)
    storage.save_session(session)
    return res["script"]


def archive(job_ctx=None):
    p = storage.load_story()
    session = storage.load_session()
    script = (session.get("draft_script") or "").strip()
    if not script:
        raise ValueError("当前没有待定稿草稿，请先运行 `script`。")
    if session.get("draft_archived"):
        raise ValueError("这份草稿已经入库过了。")

    ch_num = chapters.next_number(p)
    title = session.get("draft_title") or f"第{ch_num}章"
    summary = writing.summarize_chapter(script, p, job_ctx=job_ctx)
    if job_ctx is not None:
        job_ctx.check_cancelled()
    p.setdefault("chapters", []).append(
        {
            "chapter_num": ch_num,
            "title": title,
            "cast": session.get("draft_cast", session.get("current_cast", "")),
            "outline": session.get("draft_outline", session.get("current_outline", "")),
            "script": script,
            "summary": summary,
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    storage.archive_story(p, session)
    return summary


def storyboard(*, chapter, num_scenes, style, focus, job_ctx=None):
    p = storage.load_story()
    session = storage.load_session()
    source_chapter = chapter if chapter > 0 else session.get("board_chapter", 0)
    if source_chapter > 0:
        found = [ch for ch in p.get("chapters", []) if ch["chapter_num"] == source_chapter]
        if not found:
            raise ValueError(f"找不到第 {source_chapter} 章。")
        script = found[0]["script"]
    else:
        script = (session.get("draft_script") or "").strip()
    if not script:
        raise ValueError("没有可拆解的正文，请先运行 `script`。")

    scenes = directing.generate_storyboard(
        p,
        script,
        num_scenes=num_scenes,
        director_style=style,
        focus_hint=focus,
        job_ctx=job_ctx,
    )
    if job_ctx is not None:
        job_ctx.check_cancelled()
    session = storage.for_chapter(session, f"ch_{source_chapter}" if source_chapter else "draft")
    progress.set_storyboard(session, scenes, source_chapter)
    storage.save_session(session)
    return scenes


def compile_page(*, panel, note, job_ctx=None):
    p = storage.load_story()
    session = storage.load_session()
    storyboard = session.get("current_storyboard") or []
    if not storyboard:
        raise ValueError("找不到分镜数据，请先运行 `storyboard`。")

    page_jobs = compile_manga_page(
        p,
        storyboard,
        panel_id=panel if panel > 0 else None,
        extra_visual_note=note,
        existing_page=session.get("current_manga_page") if panel > 0 else None,
        job_ctx=job_ctx,
    )
    if job_ctx is not None:
        job_ctx.check_cancelled()
    progress.set_compiled_panels(session, page_jobs, panel)
    storage.save_session(session)
    return page_jobs
