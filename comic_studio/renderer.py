"""Generate and assemble panels. Save progress after each successful GPU request."""
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import chapters, characters, session as progress, storage
from .drawing import gpu_client, layout as manga_layout
from .drawing.prompts import build_prompts
from .config import studio, ensure_dirs, settings


def render(
    *,
    panel,
    style,
    steps,
    cfg,
    seed,
    ip_mult,
    mode,
    no_assemble,
    report=print,
    exact_seed=None,
    ip_scale=None,
    source_version=None,
    strength=0.45,
    chapter_key=None,
    project_id=None,
):
    ensure_dirs()
    session = storage.load_session()
    if project_id and project_id != session.get("project_id"):
        raise ValueError("作品已切换，请重新提交绘制。")
    if chapter_key and chapter_key != session.get("active_chapter_key"):
        raise ValueError("漫画章节已切换，请重新提交绘制。")
    page_jobs = session.get("current_manga_page") or []
    if not page_jobs:
        raise ValueError("找不到已编译的页面任务，请先运行 `compile`。")

    if session.get("board_stale"):
        report("正文已更新，当前分镜来自之前的草稿。")
    selected = [j for j in page_jobs if panel <= 0 or int(j["panel_id"]) == panel]
    if not selected:
        raise ValueError(f"未找到第 {panel} 格，请先编译该分镜。")
    if any("core_tags" not in j and not j.get("manual_prompt") for j in selected):
        if style:
            raise ValueError("旧缓存缺少核心标签，请先执行 compile 再切换画风。")
        report("旧缓存沿用原提示词，请执行一次 compile 以启用新画风配置。")
    if any("core_tags" in j for j in selected):
        report(f"本次画风：{style or studio.active}")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    for job in selected:
        pid = int(job["panel_id"])
        if "core_tags" in job:
            prompt, negative = build_prompts(job["core_tags"], style)
        else:
            prompt, negative = job["final_prompt"], job["negative_prompt"]
        if job.get("manual_prompt"):
            prompt = job["final_prompt"]
        cur_seed = -1 if seed == -1 else (seed + pid * studio.story["seed_offset"])
        if job.get("manual_negative"):
            negative = job["negative_prompt"]
        if exact_seed is not None:
            cur_seed = exact_seed
        ref_path = (
            characters.resolve_reference(job)
            if not job.get("external_cast")
            and (
                ip_scale
                if ip_scale is not None
                else ip_mult and (len(job["characters"]) == 1 or studio.weights["multi"])
            )
            else None
        )
        scale = characters.reference_scale(job["characters"], job["use_default_outfit"], ref_path)
        eff_scale = round(scale * ip_mult, 2)
        if ip_scale is not None:
            eff_scale = ip_scale if ref_path and Path(ref_path).is_file() else 0.0
        report(f"正在绘制第 {pid} 格 ({job['width']}x{job['height']}) ...")
        args = dict(
            prompt=prompt,
            negative_prompt=negative,
            steps=steps,
            cfg=cfg,
            seed=cur_seed,
            ip_ref_path=ref_path if eff_scale > 0 else None,
            ip_scale=eff_scale,
        )
        if source_version:
            source = progress.version(session.get("panel_cache", {}).get(str(pid)), source_version)
            path = Path(source["raw_path"]).resolve() if source else None
            if (
                not path
                or not path.is_relative_to(settings.output_dir.resolve())
                or not path.is_file()
            ):
                raise ValueError("精修来源图不存在或不在输出目录。")
            if not 0.2 <= strength <= 0.85:
                raise ValueError("精修幅度需在 0.20 到 0.85 之间。")
            png_bytes, used_seed, n_chunks = gpu_client.img2img(
                init_image_path=path, strength=strength, **args
            )
        else:
            png_bytes, used_seed, n_chunks = gpu_client.txt2img(
                width=job["width"], height=job["height"], **args
            )
        raw_path = (
            settings.output_dir / session.get("project_id", "")
            / f"{chapters.prefix(session)}_panel{pid}_{ts}_seed{used_seed}_{uuid4().hex[:10]}_raw.png"
        )
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        with raw_path.open("xb") as stream:
            stream.write(png_bytes)
        progress.set_rendered_panel(session, pid, raw_path, used_seed)
        report(f"   ✅ 已保存：{raw_path} (seed={used_seed}, chunks={n_chunks})")

        storage.save_session(session)

    if not no_assemble and progress.page_ready(session):
        return layout(mode=mode)
    return raw_path


def export_dir(project_id: str, chapter_num: int | str | None = None) -> Path:
    """Return data/projects/<project_id>/exports/ch_<chapter_num>/ (or draft/)."""
    pid = (project_id or "").strip()
    if not pid:
        raise ValueError("缺少 project_id，无法确定导出目录。")
    if isinstance(chapter_num, str) and chapter_num.startswith("ch_") and chapter_num[3:].isdecimal():
        folder = chapter_num
    elif isinstance(chapter_num, str) and chapter_num.isdecimal() and int(chapter_num) > 0:
        folder = f"ch_{int(chapter_num)}"
    elif isinstance(chapter_num, int) and chapter_num > 0:
        folder = f"ch_{chapter_num}"
    else:
        folder = "draft"
    return settings.data_dir / "projects" / pid / "exports" / folder


def layout(*, mode, strip=None, chapter_key=None, project_id=None):
    session = storage.load_session()
    if project_id and project_id != session.get("project_id"):
        raise ValueError("作品已切换，请重新提交绘制。")
    if chapter_key and chapter_key != session.get("active_chapter_key"):
        raise ValueError("漫画章节已切换，请重新提交绘制。")
    page_jobs = session.get("current_manga_page") or []
    panel_cache = session.get("panel_cache") or {}
    if not page_jobs or not panel_cache:
        raise ValueError("缺少页面任务或原图缓存，请先运行 `render`。")

    if not progress.page_ready(session):
        raise ValueError("请先编译并绘制所有分镜，再拼页。")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    if strip is not None:
        session["strip"] = strip
    strip_cfg = session.get("strip", {})
    kind = strip_cfg.get("layout", "webtoon")
    pid = session.get("project_id") or ""
    ch_key = session.get("active_chapter_key") or "draft"
    ch_num = session.get("board_chapter") or ch_key
    out_dir = export_dir(pid, ch_num) if pid else settings.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    page_out = out_dir / f"{chapters.prefix(session)}_{kind}_{ts}.png"
    export_info = {}
    saved_path = manga_layout.build_and_save_page(
        page_jobs,
        progress.active_images(session),
        page_out,
        mode=mode,
        out_info=export_info,
        **strip_cfg,
    )
    export_entry = dict(
        path=str(saved_path or page_out),
        layout=kind,
        created_at=datetime.now().isoformat(timespec="seconds"),
        mode=mode,
    )
    if export_info:
        export_entry.update(export_info)
    session.setdefault("exports", []).append(export_entry)
    session["bubble_mode"] = mode
    if kind == "panels":
        session.pop("page_path", None)
    else:
        session["page_path"] = str(saved_path or page_out)
    storage.save_session(session)
    return saved_path or page_out
