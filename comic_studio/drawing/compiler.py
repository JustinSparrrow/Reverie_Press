"""Compile all panels or merge a single updated panel."""
from typing import Any
from ..config import studio
from ..characters import character_roster, reference_scale
from ..jobs import JobCancelledError
from ..llm.storyboard import generate_tags
from .layout import get_manga_slot_size, auto_bubble_layout
from .prompts import build_prompts


def compile_manga_page(
    project: dict[str, Any],
    storyboard: list[dict[str, Any]],
    *,
    panel_id: int | None = None,
    extra_visual_note: str = "",
    existing_page: list[dict[str, Any]] | None = None,
    api_timeout: float = 35.0,
    job_ctx=None,
) -> list[dict[str, Any]]:
    chars_db = character_roster(project)
    total_scenes = len(storyboard)
    targets = [s for s in storyboard if s.get("id") == panel_id] if panel_id else storyboard
    if panel_id and not targets:
        raise ValueError(f"找不到分镜 {panel_id}，可选范围 1 ~ {total_scenes}。")

    if job_ctx is not None and job_ctx.on_items_init is not None:
        job_ctx.on_items_init([
            {
                "id": int(sc["id"]),
                "title": sc.get("title", f"第{sc['id']}格"),
                "status": "pending",
                "output": "",
                "error": "",
            }
            for sc in targets
        ])

    page_map = {p["panel_id"]: p for p in (existing_page or [])}
    failed_panels: list[str] = []

    for sc in targets:
        pid = int(sc["id"])
        if job_ctx is not None:
            job_ctx.check_cancelled()
            if job_ctx.on_item is not None:
                job_ctx.on_item(pid, status="running", error="")

        sw, sh, slabel = get_manga_slot_size(pid, total_scenes, project.get("frame", "portrait"))
        cast_list = sc.get("characters", [])
        shot_type = sc.get("shot_type", "upper body")
        use_default_outfit = bool(sc.get("use_default_outfit", True))

        # Keep item-level streaming isolated from job-level output_text so each
        # panel's compiled tags appear cleanly in its own row.
        panel_ctx = None
        if job_ctx is not None:
            from ..jobs import JobContext

            def _make_item_token_cb(item_id: int):
                buf: list[str] = []
                def _cb(channel: str, chunk: str) -> None:
                    if channel == "reasoning":
                        if job_ctx.on_token is not None:
                            job_ctx.on_token("reasoning", chunk)
                    else:
                        buf.append(chunk)
                        if job_ctx.on_item is not None:
                            job_ctx.on_item(item_id, output="".join(buf))
                return _cb

            panel_ctx = JobContext(
                job_id=job_ctx.job_id,
                cancel_event=job_ctx.cancel_event,
                on_token=_make_item_token_cb(pid),
                on_item=job_ctx.on_item,
                on_prompt=job_ctx.on_prompt,
            )

        try:
            core_tags = generate_tags(
                project, sc, chars_db, sw, sh, extra_visual_note, api_timeout, job_ctx=panel_ctx
            )
        except JobCancelledError:
            if job_ctx is not None and job_ctx.on_item is not None:
                job_ctx.on_item(pid, status="cancelled")
            raise
        except Exception as exc:
            if job_ctx is not None and job_ctx.on_item is not None:
                job_ctx.on_item(pid, status="error", error=str(exc))
                failed_panels.append(str(exc))
                continue
            raise

        extras = [
            sc.get("extra_tags", ""),
            *(
                studio.extra_tags[key]
                for key in sc.get("extra_presets", [])
                if key in studio.extra_tags
            ),
        ]
        core_tags = ", ".join([core_tags] + [x.strip() for x in extras if x.strip()])
        final_prompt, negative_prompt = build_prompts(core_tags)

        if job_ctx is not None and job_ctx.on_item is not None:
            job_ctx.on_item(pid, status="done", output=core_tags, error="")

        rec_name = next((name for name in cast_list if chars_db.get(name, {}).get("ref_image")), "")
        external = any(name not in chars_db for name in cast_list)
        if external:
            rec_name = ""
        rec_path = chars_db.get(rec_name, {}).get("ref_image") if rec_name else None
        rec_scale = reference_scale(cast_list, use_default_outfit, rec_path)

        b_text = (sc.get("bubble") or "").strip()
        b_style, b_corner = auto_bubble_layout(b_text, pid)

        page_map[pid] = {
            "panel_id": pid,
            "title": sc.get("title", f"第{pid}格"),
            "slot_label": slabel,
            "width": sw,
            "height": sh,
            "characters": cast_list,
            "external_cast": external,
            "shot_type": shot_type,
            "use_default_outfit": use_default_outfit,
            "final_prompt": final_prompt,
            "negative_prompt": negative_prompt,
            "core_tags": core_tags,
            "preset_name": rec_name if rec_name not in project.get("characters", {}) else "",
            "recommended_ref_name": rec_name,
            "recommended_ref_path": rec_path,
            "recommended_ip_scale": rec_scale,
            "bubble": b_text,
            "bubble_style": b_style,
            "bubble_corner": b_corner,
        }

    if failed_panels:
        raise RuntimeError(f"有 {len(failed_panels)} 格编译失败，未覆盖已保存的分镜编译结果。请点击失败格重试。")

    return [page_map[k] for k in sorted(page_map.keys())]
