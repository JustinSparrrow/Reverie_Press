"""Local edits. Invalidate only outputs derived from the changed material."""
from uuid import uuid4
from PIL import Image, ImageOps
from . import chapters, session, storage
from . import config
from .config import studio
from .drawing.prompts import build_prompts

FIELDS = {
    "title": "标题",
    "erotic_focus": "画面重点",
    "pose_and_expression": "动作与表情",
    "camera_and_lighting": "机位与光线",
    "background": "背景",
    "outfit_note": "服装说明",
}
CORNERS = {"top-right": "右上", "top-left": "左上", "bottom-right": "右下", "bottom-left": "左下"}
STYLES = {"normal": "普通", "whisper": "低语", "jagged": "强调", "narration": "旁白"}


def required(value):
    if not value.strip():
        raise ValueError("内容不能为空。")
    return value.strip()


def edit_text(op, f):
    state = storage.load_session()
    text = required(f["text"])
    if op == "edit_outline":
        result = dict(
            outline=text,
            cast=state.get("current_cast", ""),
            matched_cast=state.get("current_matched_cast", []),
        )
        session.set_outline(state, result)
    elif op == "edit_summary":
        p = storage.load_story()
        ch = next((c for c in p["chapters"] if c["chapter_num"] == int(f["chapter"])), None)
        if not ch:
            raise ValueError("章节不存在。")
        ch["summary"] = text
        storage.save_story(p)
        return
    else:
        if state.get("draft_archived"):
            raise ValueError("已归档，请先生成新草稿。")
        state = storage.for_chapter(state, "draft")
        result = dict(script=text, title=required(f["title"]))
        original_cast = state.get("draft_cast", state.get("current_cast", ""))
        session.set_draft(
            state, result, state.get("draft_outline", state.get("current_outline", ""))
        )
        state["draft_cast"] = original_cast
    storage.save_session(state)


def edit_panel(op, f, file=None):
    state = storage.load_session()
    pid = int(f["panel"])
    scene = next((s for s in state.get("current_storyboard", []) if s["id"] == pid), None)
    jobs = state.get("current_manga_page", [])
    job = next((j for j in jobs if j["panel_id"] == pid), None)
    if op == "edit_scene" and scene:
        updated = {**scene, **{key: f[key] for key in FIELDS if key in f}}
        updated["characters"] = [
            x.strip()
            for x in f["characters"].replace("，", "、").replace(",", "、").split("、")
            if x.strip()
        ]
        updated["shot_type"] = f["shot_type"]
        updated["use_default_outfit"] = "outfit" in f
        if "extra_tags" in f:
            updated["extra_tags"] = f["extra_tags"].strip()
            updated["extra_presets"] = [
                k for k in f.getlist("extra_presets") if k in studio.extra_tags
            ]
        defaults = {
            "extra_tags": "",
            "extra_presets": [],
            **dict.fromkeys(FIELDS, ""),
            "shot_type": "upper body",
            "use_default_outfit": True,
            "characters": [],
        }
        changed = any(updated.get(key) != scene.get(key, defaults.get(key)) for key in updated)
        scene.update(updated, bubble=f["bubble"])
        if changed:
            session.set_compiled_panels(state, [j for j in jobs if j["panel_id"] != pid], pid)
        elif job:
            job["bubble"] = scene["bubble"]
    elif not job:
        raise ValueError("请先编译对应分镜。")
    elif op == "edit_tags":
        tags = required(f["tags"])
        if tags != job.get("core_tags"):
            job.pop("manual_prompt", None)
            job.pop("manual_negative", None)
            job["core_tags"] = tags
            job["final_prompt"], job["negative_prompt"] = build_prompts(tags)
            session.set_compiled_panels(state, jobs, pid)
    elif op == "edit_prompt":
        final = required(f["final_prompt"])
        if "reset" in f and "core_tags" in job:
            final, job["negative_prompt"] = build_prompts(job["core_tags"])
            job.pop("manual_prompt", None)
            job.pop("manual_negative", None)
        else:
            job["manual_prompt"] = True
            if "negative_prompt" in f:
                job["negative_prompt"] = f["negative_prompt"].strip()
                job["manual_negative"] = True
        job["final_prompt"] = final
        storage.save_session(state)
        return
    elif op == "bubble":
        if f["corner"] not in CORNERS or f["shape"] not in STYLES:
            raise ValueError("气泡选项无效。")
        job.update(bubble=f["bubble"], bubble_style=f["shape"], bubble_corner=f["corner"])
        if scene:
            scene["bubble"] = job["bubble"]
    elif op == "replace_image" and file:
        output = config.settings.output_dir / state["project_id"]
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{chapters.prefix(state)}_panel{pid}_{uuid4().hex}_edited.png"
        with Image.open(file.stream) as img:
            if img.format not in {"PNG", "JPEG", "WEBP"} or img.width * img.height > 25000000:
                raise ValueError("请上传 2500 万像素内的 PNG、JPEG 或 WebP。")
            ImageOps.exif_transpose(img).convert("RGB").save(path)
        session.set_rendered_panel(state, pid, path, "本地导入")
    else:
        raise ValueError("请选择有效的分镜和文件。")
    state.pop("page_path", None)
    storage.save_session(state)
