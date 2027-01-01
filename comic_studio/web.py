"""Local, single-user comic studio. Run with python -m comic_studio.web."""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import traceback
from pathlib import Path
from threading import Lock, Thread

from flask import Flask, Response, abort, flash, redirect, render_template, request, send_file, stream_with_context, url_for
from .session import page_ready
from . import editing, jobs, session, render_queue, projects, recycle
from .jobs import JobCancelledError
from .llm import writing
from .llm.storyboard import StoryboardError
from .llm.client import STAGE_DEFAULTS, TEMPERATURES
from .drawing.layout import FRAMES

from . import characters, renderer, storage, workflow
from .config import studio, settings

app = Flask(__name__)
app.config.update(
    SECRET_KEY=secrets.token_hex(32),
    MAX_CONTENT_LENGTH=20 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Strict",
)
token = secrets.token_urlsafe()
lock = Lock()
tabs = dict(shelf="漫画书架", project="作品设定", cast="角色库", story="剧本", board="分镜", render="绘制与拼页", options="参数设置")
aliases = {"plan": "story", "compile": "board", "layout": "render"}
stages = dict(plan="策划", script="编剧", archive="摘要", board="导演", compile="标签")


def configure_operation_log():
    path = settings.data_dir / "logs" / "studio.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    except OSError:
        app.logger.warning("无法打开操作日志，仅使用终端记录。")
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    app.logger.addHandler(handler)


def log_failure(op, exc, form_data=None):
    # Avoid logging request bodies, model responses, credentials or provider URLs.
    event = secrets.token_hex(4)
    cause = exc.__cause__ or exc
    frames = traceback.extract_tb(cause.__traceback__)
    trace = " > ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
    detail = str(exc) if isinstance(exc, StoryboardError) else ""
    if isinstance(cause, json.JSONDecodeError):
        detail += f" JSON {cause.msg} line={cause.lineno} column={cause.colno}"
    status = getattr(cause, "status_code", None)
    if isinstance(status, int):
        detail += f" HTTP {status}"
    count = None
    if op == "board":
        if form_data is not None:
            raw_count = form_data.get("count")
            try:
                count = int(raw_count) if raw_count is not None else None
            except (TypeError, ValueError):
                count = None
        else:
            count = request.form.get("count", type=int)
    app.logger.error("[%s] /run/%s failed %s %s %s %s", event,
                     op if op.isidentifier() else "unknown", type(cause).__name__,
                     f"count={count}" if count is not None else "", detail, trace)
    return event


@app.before_request
def local_only():
    if request.host.split(":")[0] not in ("localhost", "127.0.0.1"):
        abort(403)
    if (
        request.method in ("POST", "PUT", "DELETE")
        and (request.headers.get("X-CSRF-Token") or request.form.get("token")) != token
    ):
        abort(403)


@app.after_request
def private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def project():
    return storage.load_story() if projects.active_id() else {}


def save_project(f, new=False):
    fields = ("title", "world_setting", "style_guide", "content_scale", "custom_scale")
    if any(not isinstance(f.get(k, ""), str) for k in fields) or not f.get("title", "").strip():
        raise ValueError("请填写作品名称并检查设定。")
    scale = f.get("content_scale", "")
    custom = scale == "custom"
    if custom:
        scale = editing.required(f.get("custom_scale", ""))
    elif scale and scale not in studio.content_scales:
        raise ValueError("该内容尺度已不存在，请刷新后重新选择。")
    storage.init_story(
        f["title"], f.get("world_setting" if new else "world", ""),
        f.get("style_guide" if new else "style", ""),
        content_scale=scale, custom_scale=custom, new=new,
    )


@app.get("/api/projects")
def list_projects():
    return projects.listing()


@app.post("/api/projects")
@app.post("/api/projects/switch")
@app.delete("/api/projects/<project_id>")
def manage_projects(project_id=None):
    if not lock.acquire(blocking=False):
        return {"error": "已有任务执行中，请稍后重试。"}, 409
    try:
        queue = render_queue.status()
        if queue["running"] and (not project_id or project_id == queue.get("project_id")
                                 or project_id == projects.active_id()):
            return {"error": "正在绘制，请等待队列结束后再操作。"}, 409
        if project_id:
            projects.remove(project_id)
            return projects.listing()
        data = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(data, dict):
            raise ValueError("请检查作品信息。")
        if request.path == "/api/projects/switch":
            projects.switch(data.get("project_id"))
        else:
            save_project(data, new=True)
        state = storage.load_session()
        return dict(project_id=projects.active_id(), project=project(), session=state,
                    chapters=storage.list_chapters()["chapters"])
    except ValueError as exc:
        return {"error": str(exc)}, 400
    finally:
        lock.release()


@app.get("/api/trash")
def trash():
    return recycle.listing()


@app.delete("/api/trash")
@app.delete("/api/trash/<kind>/<item_id>")
def purge_trash(kind=None, item_id=None):
    if kind not in (None, "projects", "chapters"):
        abort(404)
    data = request.get_json(silent=True)
    confirmation = "永久删除" if kind else "清空回收站"
    if not isinstance(data, dict) or data.get("confirmation") != confirmation:
        return {"error": "请先确认永久删除操作。"}, 400
    if not lock.acquire(blocking=False):
        return {"error": "已有任务执行中，请稍后重试。"}, 409
    try:
        if render_queue.status()["running"]:
            return {"error": "请等待绘制队列结束后再清理。"}, 409
        return recycle.purge(kind, item_id, data.get("revision"), data.get("project_id"))
    except FileExistsError as exc:
        return {"error": str(exc)}, 409
    except FileNotFoundError:
        return {"error": "未找到目标，请刷新回收站。"}, 404
    except (ValueError, RuntimeError):
        return {"error": "无法安全核对存档与图片引用，请检查损坏的 JSON 或链接目录。"}, 409
    except OSError:
        return {"error": "清理未完成，请检查文件权限并刷新回收站。"}, 500
    finally:
        lock.release()


@app.post("/api/trash/projects/<item_id>/restore")
@app.post("/api/trash/chapters/<item_id>/restore")
def restore_item(item_id):
    if not lock.acquire(blocking=False):
        return {"error": "已有任务执行中，请稍后重试。"}, 409
    try:
        if render_queue.status()["running"]:
            return {"error": "请等待绘制队列结束后再恢复。"}, 409
        if request.path.startswith("/api/trash/projects/"):
            result = projects.restore(item_id)
            message = f"《{result['title']}》已恢复到漫画书架。"
        else:
            payload = request.get_json(silent=True) if request.is_json else request.form
            if not isinstance(payload, dict) or not payload.get("project_id"):
                return {"error": "请指定章节所属作品。"}, 400
            if payload["project_id"] != projects.active_id():
                return {"error": "作品已切换，请刷新回收站。"}, 409
            result = storage.restore_chapter(item_id, payload["project_id"])
            message = f"《{result['title']}》已恢复为第 {result['chapter_num']} 章。"
        return dict(result, message=message)
    except FileNotFoundError:
        return {"error": "备份不存在或已经恢复，请刷新回收站。"}, 404
    except FileExistsError:
        return {"error": "目标目录或存档已存在，未覆盖。请刷新回收站。"}, 409
    except (ValueError, OSError):
        return {"error": "无法恢复，请检查备份内容和目录权限。"}, 400
    finally:
        lock.release()


@app.get("/")
def home():
    tab = request.args.get("tab", "project")
    tab = aliases.get(tab, tab)
    if tab not in tabs and tab != "trash":
        abort(404)
    with lock:
        queue_state = render_queue.status()
        p, state = project(), storage.load_session()
        choices = (
            storage.list_chapters()["chapters"] if tab in ("board", "render", "project") else []
        )
        current = next(
            (ch for ch in choices if ch["chapter_key"] == state["active_chapter_key"]), None
        )
        cards = characters.character_roster(p)
        ready = {
            name for name, card in cards.items() if Path(card.get("ref_image") or "").is_file()
        }
        return render_template(
            "studio.html",
            tabs=tabs,
            recycled=trash() if tab == "trash" else None,
            books=projects.listing()["projects"] if tab == "shelf" else [],
            tab=tab,
            focus_panel=request.args.get("panel", type=int),
            token=token,
            p=p,
            s=state,
            cards=cards,
            chapter_list=choices,
            current=current,
            scale_name=studio.content_scale(p)[0],
            ready=ready,
            can_layout=page_ready(state),
            tone_key=studio.tone_key(p),
            active_images=session.active_images(state),
            render_status=queue_state,
            preview_id=request.args.get("preview"),
            version_labels={"keep": "保留", "candidate": "备选", "redo": "打回重做"},
            all_compiled=bool(state.get("current_manga_page"))
            and (
                not state.get("current_storyboard")
                or {j["panel_id"] for j in state["current_manga_page"]}
                == {sc["id"] for sc in state["current_storyboard"]}
            ),
            jobs={j["panel_id"]: j for j in state.get("current_manga_page", [])},
            d=studio,
            g={**studio.generation, **p.get("render_defaults", {})},
            temps={**TEMPERATURES, **p.get("temperatures", {})},
            stages=stages,
            frames=FRAMES,
            fields=editing.FIELDS,
            corners=editing.CORNERS,
            shapes=editing.STYLES,
            following=next(iter(list(tabs)[list(tabs).index(tab) + 1 :]), None) if tab in tabs else None,
            model=settings.venice_model,
        )


@app.get("/image/<kind>/<key>")
def image(kind, key):
    with projects.lock:
        if "project_id" in request.args and request.args["project_id"] != projects.active_id():
            abort(409)
        if kind == "cast":
            path = characters.character_roster(project()).get(key, {}).get("ref_image")
        else:
            state = storage.load_session()
    if kind == "cast":
        root = settings.refs_dir
    else:
        if (
            request.args.get("chapter_key", state["active_chapter_key"])
            != state["active_chapter_key"]
        ):
            abort(409)
        if kind in ("export", "export_zip"):
            entries = state.get("exports", [])
            if not key.isdecimal() or int(key) >= len(entries):
                abort(404)
            entry = entries[int(key)]
            path = entry.get("zip_path") if kind == "export_zip" else entry["path"]
        else:
            path = (
                state.get("page_path")
                if kind == "page"
                else (
                    session.version(
                        state.get("panel_cache", {}).get(key), request.args.get("version")
                    )
                    or {}
                ).get("raw_path")
            )
        root = settings.output_dir
    allowed_roots = [root.resolve()]
    if kind in ("export", "export_zip", "page"):
        allowed_roots.append((settings.data_dir / "projects").resolve())
    if (
        not path
        or not Path(path).is_file()
        or not any(Path(path).resolve().is_relative_to(r) for r in allowed_roots)
    ):
        abort(404)
    if kind == "panel" and request.args.get("thumb"):
        from io import BytesIO
        from PIL import Image

        buf = BytesIO()
        with Image.open(path) as im:
            im.thumbnail((160, 180))
            im.convert("RGB").save(buf, "JPEG", quality=85)
        buf.seek(0)
        return send_file(buf, mimetype="image/jpeg")
    force_download = kind == "export_zip" or (
        kind in ("export", "page") and request.args.get("download") == "1"
    )
    if force_download:
        return send_file(path, as_attachment=True, download_name=Path(path).name)
    return send_file(path)


@app.put("/api/chapters/<int:chapter_num>")
@app.post("/api/chapters/<int:chapter_num>/resummarize")
@app.delete("/api/chapters/<int:chapter_num>")
def manage_chapter(chapter_num):
    if not lock.acquire(blocking=False):
        return {"error": "已有任务执行中，请稍后再试。"}, 409
    try:
        if render_queue.status()["running"]:
            return {"error": "请等待绘制队列结束后再管理章节。"}, 409
        data = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(data, dict):
            return {"error": "请检查章节参数。"}, 400
        active = projects.active_id()
        if not active or data.get("project_id", active) != active:
            return {"error": "作品已切换，请刷新页面。"}, 409
        if request.method == "DELETE":
            key = storage.delete_chapter(chapter_num)
            return {"deleted": chapter_num, "active_chapter_key": key}
        if request.method == "POST":
            p, ch = storage.archived_chapter(chapter_num)
            try:
                summary = writing.summarize_chapter(ch["script"], p).strip()
            except Exception:
                return {"error": "摘要生成失败，请检查文本服务。原摘要已保留。"}, 502
            if not summary:
                return {"error": "生成的摘要为空，原摘要已保留。"}, 502
            changes = {"summary": summary}
        else:
            changes = {}
            for field in ("title", "text", "summary"):
                if field in data:
                    value = data[field]
                    if not isinstance(value, str) or not value.strip():
                        return {"error": "标题、正文和摘要应为非空文本。"}, 400
                    changes["script" if field == "text" else field] = value.strip()
            if not changes:
                return {"error": "请提供标题、正文或摘要。"}, 400
        chapter = storage.update_chapter(chapter_num, changes)
        return dict(chapter_num=chapter_num, title=chapter["title"],
                    text=chapter["script"], summary=chapter.get("summary", ""))
    except LookupError:
        return {"error": "归档章节不存在。"}, 404
    except OSError:
        return {"error": "存档读写失败，请检查文件和目录权限。"}, 500
    finally:
        lock.release()


@app.get("/api/comic/chapters")
def comic_chapters():
    with projects.lock:
        return dict(storage.list_chapters(), project_id=projects.active_id())


@app.post("/api/comic/switch")
def switch_comic():
    if not lock.acquire(blocking=False):
        return {"error": "已有任务执行中，暂时无法切换。"}, 409
    try:
        if render_queue.status()["running"]:
            return {"error": "正在绘制，请等待队列完成或取消后再切换。"}, 409
        payload = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(payload, dict) or not isinstance(payload.get("chapter_key"), str):
            return {"error": "请选择章节。"}, 400
        if "project_id" in payload and payload["project_id"] != projects.active_id():
            return {"error": "作品已切换，请刷新页面。"}, 409
        return storage.switch_chapter(payload["chapter_key"])
    except ValueError as exc:
        return {"error": str(exc)}, 400
    finally:
        lock.release()


@app.get("/api/render/status")
def render_status():
    status = render_queue.status()
    if status.get("project_id") and status["project_id"] != projects.active_id():
        return dict(running=False, completed=0, total=0, results=[], errors=[], cancelled=False,
                    task_id=None, current_panel=None, elapsed=0)
    return status


@app.post("/api/render/cancel")
def cancel_render():
    if "project_id" in request.form and request.form["project_id"] != projects.active_id():
        return {"error": "作品已切换，请刷新页面。"}, 409
    key = request.form.get("chapter_key")
    if key and key != render_queue.status().get("chapter_key"):
        return {"error": "当前章节与队列不匹配。"}, 409
    render_queue.cancel()
    return render_queue.status()


def enqueue(f, tune=False, job_id=None):
    state = storage.load_session()
    jobs = {j["panel_id"]: j for j in state.get("current_manga_page", [])}
    cache = state.get("panel_cache", {})
    pid = int(f.get("panel", 0))
    if tune:
        if pid not in jobs:
            raise ValueError("请先编译此分镜。")
        targets = [pid]
    elif "redo_panels" in f:
        targets = [k for k in jobs if session.needs_redraw(cache.get(str(k)))]
    elif "all_panels" in f or not pid:
        targets = list(jobs)
    elif pid in jobs:
        targets = [pid]
    else:
        raise ValueError("分镜不存在。")
    defaults = {**studio.generation, **project().get("render_defaults", {})}
    style = f.get("style", studio.active)
    mode = f.get("mode", state.get("bubble_mode", studio.layout["mode"]))
    if style not in studio.styles or mode not in ("vertical", "horizontal", "none"):
        raise ValueError("未知画风或排版模式。")
    steps = int(f.get("steps", defaults["steps"]))
    cfg = float(f.get("cfg", defaults["cfg"]))
    seed = int(f.get("seed", defaults["seed"]))
    mult = float(f.get("ip_mult", defaults["ip_mult"]))
    if steps < 1 or seed < -1 or not all(0 <= v < float("inf") for v in (cfg, mult)):
        raise ValueError("绘制参数无效。")
    params = dict(
        style=style,
        steps=steps,
        cfg=cfg,
        seed=seed,
        ip_mult=mult,
        mode=mode,
        chapter_key=state["active_chapter_key"],
        project_id=state["project_id"],
    )
    if tune:
        params["exact_seed"] = seed
        if f.get("ip_scale"):
            ip = float(f["ip_scale"])
            if not 0 <= ip < float("inf"):
                raise ValueError("参考图权重无效。")
            params["ip_scale"] = ip
        if "img2img" in f:
            vid = f.get("version_id")
            strength = float(f.get("strength", 0.45))
            if (
                not vid
                or not session.version(cache.get(str(pid)), vid)
                or not 0.2 <= strength <= 0.85
            ):
                raise ValueError("请先选择精修版本，幅度范围为 0.20 至 0.85。")
            params.update(source_version=vid, strength=strength)
        if "final_prompt" in f and any(
            f.get(key) != jobs[pid].get(key) for key in ("final_prompt", "negative_prompt")
        ):
            editing.edit_panel("edit_prompt", f)
    return render_queue.submit(targets, params, not tune and "skip" not in f, job_id=job_id)


def execute(op, f):
    if op == "init":
        save_project(f)
    elif op == "tone":
        if f["tone_level"] not in studio.tone_levels:
            raise ValueError("未知的叙事档位。")
        p = storage.load_story()
        p["active_tone_level"] = f["tone_level"]
        storage.save_story(p)
    elif op == "version":
        state = storage.load_session()
        session.select_version(state, int(f["panel"]), f["version_id"], f["status"])
        storage.save_session(state)
    elif op == "reorder":
        if f["action"] == "delete" and f.get("confirmed") != "yes":
            raise ValueError("请确认删除分镜。")
        state = storage.load_session()
        target = session.reorder(state, int(f["panel"]), f["action"])
        storage.save_session(state)
        return target
    elif op == "tune" and f.get("tune_action") == "save":
        editing.edit_panel("edit_prompt", f)
    elif op in ("render", "tune"):
        enqueue(f, op == "tune")
    elif op in ("edit_outline", "edit_script", "edit_summary"):
        editing.edit_text(op, f)
    elif op in ("edit_scene", "edit_tags", "edit_prompt", "bubble", "replace_image"):
        editing.edit_panel(op, f, request.files.get("picture"))
    elif op == "options":
        p = storage.load_story()
        temps = {k: float(f[k]) for k in TEMPERATURES}
        defaults = dict(
            steps=int(f["steps"]),
            cfg=float(f["cfg"]),
            seed=int(f["seed"]),
            ip_mult=float(f["ip_mult"]),
        )
        if not all(0 <= v <= 2 for v in temps.values()) or f["frame"] not in FRAMES:
            raise ValueError("采样温度需在 0 到 2 之间，请检查画幅。")
        if (
            defaults["steps"] < 1
            or defaults["seed"] < -1
            or not all(0 <= defaults[k] < float("inf") for k in ("cfg", "ip_mult"))
        ):
            raise ValueError("绘图参数无效。")
        p.update(temperatures=temps, frame=f["frame"], render_defaults=defaults)
        storage.save_story(p)
    elif op == "upload":
        characters.upload_reference(f["name"], project(), request.files["picture"].stream)
    elif op == "plan":
        workflow.plan(
            idea=f["idea"],
            cast="、".join(filter(None, f.getlist("cast"))),
            tone=f["tone"],
            recent=int(f.get("recent", studio.story["recent"])),
        )
    elif op == "script":
        workflow.script(
            direction=f["direction"],
            length=f["length"],
            title=f["title"],
            no_outline="no_outline" in f,
        )
    elif op == "archive":
        workflow.archive()
    elif op == "board":
        if not 1 <= int(f["count"]) <= 24:
            raise ValueError("分镜数量需在 1 至 24 之间。")
        workflow.storyboard(
            chapter=storage.load_session()["board_chapter"],
            num_scenes=int(f["count"]),
            style=f["style"],
            focus=f["focus"],
        )
    elif op == "compile":
        workflow.compile_page(panel=int(f["panel"]), note=f["note"])
    elif op == "layout":
        if f["mode"] not in ("vertical", "horizontal", "none"):
            raise ValueError("未知排版模式")
        strip = None
        if "width" in f or "layout" in f:
            width, gap = int(f.get("width", 1080)), int(f.get("gap", 72))
            kind = f.get("layout", "panels")
            slice_zip = kind == "webtoon" and ("slice_zip" in f)
            slice_max_height = int(f.get("slice_max_height", 5000))
            if kind not in ("panels", "webtoon", "b5") or not 320 <= width <= 2048 or not 0 <= gap <= 1000:
                raise ValueError("请检查排版模式、导出宽度和画面间距。")
            if slice_zip and not 2000 <= slice_max_height <= 15000:
                raise ValueError("切片最大高度需在 2000 至 15000 像素之间。")
            strip = dict(
                width=width,
                gap=gap,
                layout=kind,
                border="border" in f,
                slice_zip=slice_zip,
                slice_max_height=slice_max_height,
            )
        renderer.layout(mode=f["mode"], strip=strip)
        return
    else:
        raise ValueError("未知操作")


ASYNC_ACTIONS = ("plan", "script", "board", "compile", "render", "archive")


def _extract_form_snapshot(f):
    return {
        "idea": f.get("idea", ""),
        "cast": "、".join(filter(None, f.getlist("cast"))),
        "tone": f.get("tone", ""),
        "recent": f.get("recent", str(studio.story["recent"])),
        "direction": f.get("direction", ""),
        "length": f.get("length", ""),
        "title": f.get("title", ""),
        "no_outline": "no_outline" in f,
        "count": f.get("count", "4"),
        "style": f.get("style", ""),
        "focus": f.get("focus", ""),
        "panel": f.get("panel", "0"),
        "note": f.get("note", ""),
    }


def _format_job_error(op, exc, form_snapshot):
    if isinstance(exc, StoryboardError):
        event = log_failure(op, exc, form_snapshot)
        return f"{exc}（日志编号 {event}）"
    if isinstance(exc, json.JSONDecodeError):
        event = log_failure(op, exc, form_snapshot)
        return f"读取 JSON 数据失败，请检查服务响应或本地存档。（日志编号 {event}）"
    if isinstance(exc, (ValueError, FileNotFoundError)):
        log_failure(op, exc, form_snapshot)
        return str(exc)[:300]
    event = log_failure(op, exc, form_snapshot)
    return f"{type(exc).__name__}：{str(exc)[:220]}（日志编号 {event}）"


def _run_llm_job(job_id, op, snap):
    job_ctx = jobs.make_context(job_id)
    jobs.update_job(job_id, status="running")
    try:
        if op == "plan":
            workflow.plan(
                idea=snap["idea"],
                cast=snap["cast"],
                tone=snap["tone"],
                recent=int(snap["recent"]),
                job_ctx=job_ctx,
            )
        elif op == "script":
            workflow.script(
                direction=snap["direction"],
                length=snap["length"],
                title=snap["title"],
                no_outline=snap["no_outline"],
                job_ctx=job_ctx,
            )
        elif op == "archive":
            workflow.archive(job_ctx=job_ctx)
        elif op == "board":
            count = int(snap["count"])
            if not 1 <= count <= 24:
                raise ValueError("分镜数量需在 1 至 24 之间。")
            workflow.storyboard(
                chapter=storage.load_session()["board_chapter"],
                num_scenes=count,
                style=snap["style"],
                focus=snap["focus"],
                job_ctx=job_ctx,
            )
        elif op == "compile":
            workflow.compile_page(
                panel=int(snap["panel"]),
                note=snap["note"],
                job_ctx=job_ctx,
            )
        else:
            raise ValueError(f"不支持的异步操作：{op}")
        job_ctx.check_cancelled()
        jobs.update_job(job_id, status="done")
    except JobCancelledError:
        jobs.cancel_job(job_id)
    except Exception as exc:
        if job_ctx.cancel_event.is_set():
            jobs.cancel_job(job_id)
            return
        jobs.update_job(job_id, status="error", error=_format_job_error(op, exc, snap))


@app.post("/api/run/<op>")
def api_run(op):
    if op not in ASYNC_ACTIONS:
        return {"error": f"不支持的异步操作：{op}"}, 400
    f = request.form
    with lock:
        if render_queue.status()["running"]:
            return {"error": "绘制中，请等待完成或取消剩余队列后再操作。"}, 409
        if jobs.has_active_job(projects.active_id()):
            return {"error": "已有后台生成任务运行中，请等待完成或先点击停止。"}, 409
        state = storage.load_session()
        if "chapter_key" in f and f["chapter_key"] != state["active_chapter_key"]:
            return {"error": "章节已切换，未启动任务。请刷新页面。"}, 409
        if "project_id" in f and f["project_id"] != (projects.active_id() or ""):
            return {"error": "作品已切换，未启动任务。请刷新页面。"}, 409

        # Basic upfront validation before creating background job
        try:
            if op == "board":
                count = int(f.get("count", 0))
                if not 1 <= count <= 24:
                    raise ValueError("分镜数量需在 1 至 24 之间。")
            elif op == "compile":
                if not state.get("current_storyboard"):
                    raise ValueError("找不到分镜数据，请先生成分镜。")
            elif op == "archive":
                if not (state.get("draft_script") or "").strip():
                    raise ValueError("当前没有待定稿草稿，请先生成正文。")
                if state.get("draft_archived"):
                    raise ValueError("这份草稿已经入库过了。")
        except (ValueError, TypeError) as exc:
            return {"error": str(exc)}, 400

        model_name = STAGE_DEFAULTS.get(op, {}).get("model", settings.venice_model)
        if op == "render":
            model_name = f.get("style", studio.active)

        job = jobs.create_job(
            project_id=state.get("project_id") or projects.active_id() or "",
            chapter_key=state.get("active_chapter_key") or "",
            stage=op,
            model=model_name,
            status="queued",
            meta={"note": f.get("note", "")} if op == "compile" else {},
        )

        if op == "render":
            try:
                enqueue(f, False, job_id=job.job_id)
            except Exception as exc:
                jobs.update_job(job.job_id, status="error", error=str(exc))
                return {"error": str(exc)}, 400
            return {"job_id": job.job_id, "stage": op}, 202

        snap = _extract_form_snapshot(f)
        Thread(
            target=_run_llm_job,
            args=(job.job_id, op, snap),
            daemon=True,
            name=f"studio-job-{op}-{job.job_id}",
        ).start()
        return {"job_id": job.job_id, "stage": op}, 202


@app.get("/api/jobs/current")
def api_jobs_current():
    project_id = request.args.get("project_id") or projects.active_id() or ""
    chapter_key = request.args.get("chapter_key") or ""
    if not chapter_key and project_id:
        try:
            chapter_key = storage.load_session().get("active_chapter_key") or ""
        except Exception:
            chapter_key = ""
    stages_map = jobs.list_current(project_id=project_id, chapter_key=chapter_key)
    active = next(
        (j["job_id"] for j in stages_map.values() if j.get("status") in ("queued", "running")),
        None,
    )
    return {"project_id": project_id, "chapter_key": chapter_key, "stages": stages_map, "active_job_id": active}


@app.get("/api/jobs/<job_id>/stream")
def api_job_stream(job_id):
    return Response(
        stream_with_context(jobs.subscribe(job_id, heartbeat_seconds=15.0)),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/jobs/<job_id>/cancel")
def api_job_cancel(job_id):
    job = jobs.get_job(job_id)
    if not job:
        return {"ok": False, "error": "任务不存在或已过期。"}, 404
    if job.get("stage") == "render" and render_queue.status().get("job_id") == job_id:
        render_queue.cancel()
    ok = jobs.cancel_job(job_id)
    return {"ok": ok, "job_id": job_id}


@app.post("/api/open_export_dir")
def api_open_export_dir():
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, dict):
        return {"ok": False, "error": "参数格式错误。"}, 400
    project_id = str(data.get("project_id") or projects.active_id() or "").strip()
    if not project_id or not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
        return {"ok": False, "error": "无效的 project_id。"}, 400
    chapter_num = data.get("chapter_num")
    if chapter_num in (None, ""):
        chapter_num = data.get("chapter_key")
    if isinstance(chapter_num, str) and chapter_num.isdecimal():
        chapter_num = int(chapter_num)
    try:
        dir_path = renderer.export_dir(project_id, chapter_num).resolve()
        projects_root = (settings.data_dir / "projects").resolve()
        if not dir_path.is_relative_to(projects_root):
            return {"ok": False, "error": "导出目录越界，已拒绝打开。"}, 403
        dir_path.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(str(dir_path))
        return {"ok": True, "path": str(dir_path)}
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": f"打开目录失败：{exc}"}, 500


@app.post("/api/jobs/<job_id>/retry_item")
def api_job_retry_item(job_id):
    job = jobs.get_job(job_id)
    if not job:
        return {"ok": False, "error": "任务不存在或已过期。"}, 404
    if job.get("stage") != "compile":
        return {"ok": False, "error": "仅支持重试标签编译任务中的单个分镜。"}, 400
    data = request.get_json(silent=True) if request.is_json else request.form
    try:
        panel_id = int((data or {}).get("panel_id", 0))
    except (TypeError, ValueError):
        return {"ok": False, "error": "无效的 panel_id。"}, 400
    if panel_id < 1:
        return {"ok": False, "error": "请提供有效的 panel_id。"}, 400
    if jobs.has_active_job(projects.active_id()):
        return {"ok": False, "error": "已有任务正在运行中，请稍后再重试。"}, 409

    note = (data or {}).get("note") or job.get("meta", {}).get("note", "")
    new_job = jobs.create_job(
        project_id=job.get("project_id") or projects.active_id() or "",
        chapter_key=job.get("chapter_key") or "",
        stage="compile",
        model=job.get("model") or STAGE_DEFAULTS["compile"]["model"],
        status="queued",
        meta={"note": note, "retry_of": job_id, "panel_id": panel_id},
    )
    snap = {"panel": str(panel_id), "note": note}
    Thread(
        target=_run_llm_job,
        args=(new_job.job_id, "compile", snap),
        daemon=True,
        name=f"studio-retry-{panel_id}-{new_job.job_id}",
    ).start()
    return {"ok": True, "job_id": new_job.job_id, "panel_id": panel_id}, 202


@app.post("/run/<op>")
def run(op):
    tab = request.form.get("tab", "project")
    if not lock.acquire(blocking=False):
        return "已有任务正在执行，请稍后刷新。", 409
    target = None
    try:
        if render_queue.status()["running"]:
            return "绘制中，请等待完成或取消剩余队列后再修改。", 409
        if (
            "chapter_key" in request.form
            and request.form["chapter_key"] != storage.load_session()["active_chapter_key"]
        ):
            return "章节已切换，未保存旧页面的修改。请刷新页面。", 409
        if "project_id" in request.form and request.form["project_id"] != (projects.active_id() or ""):
            return "作品已切换，未保存旧页面的修改。请刷新页面。", 409
        target = execute(op, request.form)
        if op == "tone" and request.accept_mimetypes.best == "application/json":
            return {"saved": True}
        queued = op == "render" or (op == "tune" and request.form.get("tune_action") != "save")
        flash("已加入绘制队列" if queued else "操作完成")
    except StoryboardError as exc:
        event = log_failure(op, exc)
        flash(f"{exc}（日志编号 {event}）", "error")
    except json.JSONDecodeError as exc:
        event = log_failure(op, exc)
        flash(f"读取 JSON 数据失败，请检查服务响应或本地存档。（日志编号 {event}）", "error")
    except FileExistsError as exc:
        log_failure(op, exc)
        flash("已有参考图，未覆盖原文件。", "error")
    except (ValueError, FileNotFoundError) as exc:
        log_failure(op, exc)
        if op == "tone" and request.accept_mimetypes.best == "application/json":
            return {"saved": False}, 400
        flash(str(exc)[:220], "error")
    except ModuleNotFoundError as exc:
        log_failure(op, exc)
        flash(f"缺少依赖 {exc.name}，请安装 requirements.txt", "error")
    except Exception as exc:
        event = log_failure(op, exc)
        flash(f"操作失败（{type(exc).__name__}），请检查输入、服务连接和依赖。（日志编号 {event}）", "error")
    finally:
        lock.release()
    if target is not None:
        return redirect(url_for("home", tab="board", panel=target, _anchor=f"scene-{target}"), 303)
    if tab == "render" and op in ("version", "replace_image", "tune"):
        return redirect(
            url_for(
                "home",
                tab="render",
                preview=request.form.get("version_id") if op == "version" else None,
                _anchor="panel-" + request.form.get("panel", ""),
            ),
            303,
        )
    if tab == "board" and request.form.get("panel", type=int):
        pid = request.form.get("panel", type=int)
        return redirect(url_for("home", tab=tab, panel=pid, _anchor=f"scene-{pid}"), 303)
    return redirect(url_for("home", tab=tab), 303)


if __name__ == "__main__":
    configure_operation_log()
    projects.workspace()
    app.run(host="127.0.0.1", port=7860, debug=False, use_reloader=False, threaded=True)
