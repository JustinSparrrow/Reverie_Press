"""State transitions shared by the CLI and web UI. Never delete historical images."""
from pathlib import Path
from datetime import datetime
from uuid import uuid4


def set_outline(state, result):
    # Capture legacy drafts before replacing their only copy of the outline.
    if state.get("draft_script") and not state.get("draft_archived"):
        state.setdefault("draft_outline", state.get("current_outline", ""))
        state.setdefault("draft_cast", state.get("current_cast", ""))
    state.update(
        current_outline=result["outline"],
        current_cast=result["cast"],
        current_matched_cast=result["matched_cast"],
    )


def set_draft(state, result, outline):
    state.update(
        draft_title=result["title"],
        draft_script=result["script"],
        draft_archived=False,
        draft_outline=outline,
        draft_cast=state.get("current_cast", ""),
    )
    # Explicitly selected archived chapters are independent of the current draft.
    if state.get("current_storyboard") and not state.get("board_chapter"):
        state["board_stale"] = True


def set_storyboard(state, scenes, chapter):
    state.update(current_storyboard=scenes, board_chapter=chapter)
    for key in ("board_stale", "current_manga_page", "panel_cache", "page_path"):
        state.pop(key, None)


def migrate(state):
    """Upgrade old cache entries in memory; persist on the next session save."""
    if not isinstance(state.get("panel_cache"), dict):
        state.pop("panel_cache", None)
        return state
    for key, item in list(state["panel_cache"].items()):
        if isinstance(item, str):
            item = {"raw_path": item}
        if isinstance(item, dict) and isinstance(item.get("versions"), list):
            continue
        path = item.get("raw_path") if isinstance(item, dict) else None
        if not path:
            state["panel_cache"].pop(key)
            continue
        try:
            created = (
                datetime.fromtimestamp(Path(path).stat().st_mtime)
                .astimezone()
                .isoformat(timespec="seconds")
            )
        except (OSError, ValueError):
            created = "未知"
        first = dict(
            version_id="v1",
            raw_path=path,
            seed=item.get("seed", -1),
            created_at=created,
            status="keep",
        )
        state["panel_cache"][key] = dict(versions=[first], active_version_id="v1")
    return state


def version(item, version_id=None):
    if not item:
        return None
    if "versions" not in item:
        return item if not version_id and item.get("raw_path") else None
    selected = version_id or item.get("active_version_id")
    return next((v for v in item["versions"] if v["version_id"] == selected), None)


def active_images(state):
    return {
        key: v
        for key, item in state.get("panel_cache", {}).items()
        if (v := version(item)) is not None
    }


def needs_redraw(item):
    if not item or not item.get("versions"):
        return True
    return item.get(
        "redo_requested", any(v["status"] == "redo" for v in item["versions"])
    ) or not any(Path(v["raw_path"]).is_file() for v in item["versions"])


def select_version(state, pid, vid, status):
    item = state.get("panel_cache", {}).get(str(pid))
    selected = version(item, vid)
    if not vid or not selected or status not in ("keep", "candidate", "redo"):
        raise ValueError("无效的版本或选片状态。")
    previous = item.get("active_version_id")
    if status == "keep":
        for v in item["versions"]:
            if v["status"] == "keep":
                v["status"] = "candidate"
        item["active_version_id"] = vid
        item["redo_requested"] = False
    elif previous == vid:
        item["active_version_id"] = None
    selected["status"] = status
    if status == "redo":
        item["redo_requested"] = True
    elif status == "candidate" and not any(v["status"] == "redo" for v in item["versions"]):
        item["redo_requested"] = False
    if previous != item.get("active_version_id"):
        state.pop("page_path", None)


def set_compiled_panels(state, jobs, panel):
    state["current_manga_page"] = jobs
    # Recompilation invalidates the selection, never the history.
    for key, item in state.get("panel_cache", {}).items():
        if panel <= 0 or key == str(panel):
            if active := version(item):
                active["status"] = "candidate"
            item.update(active_version_id=None, redo_requested=True)
    state.pop("page_path", None)


def set_rendered_panel(state, pid, path, seed):
    item = state.setdefault("panel_cache", {}).setdefault(
        str(pid), {"versions": [], "active_version_id": None}
    )
    vid = uuid4().hex
    active = version(item)
    keep = not active or not Path(active["raw_path"]).is_file()
    item["versions"].append(
        dict(
            version_id=vid,
            raw_path=str(path),
            seed=seed,
            created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            status="candidate",
        )
    )
    item["redo_requested"] = False
    if keep:
        select_version(state, pid, vid, "keep")
    return vid


def page_ready(state):
    jobs = state.get("current_manga_page") or []
    panels = {job["panel_id"] for job in jobs}
    scenes = state.get("current_storyboard") or []
    if scenes and {scene["id"] for scene in scenes} != panels:
        return False
    cache = active_images(state)
    return bool(jobs) and all(
        Path(cache.get(str(pid), {}).get("raw_path") or "").is_file() for pid in panels
    )


def reorder(state, pid, action):
    scenes = list(state.get("current_storyboard", []))
    index = next((i for i, sc in enumerate(scenes) if sc["id"] == pid), None)
    if action == "insert" and pid == 0 and not scenes:
        index = -1
    if index is None:
        raise ValueError("分镜不存在。")
    if action in ("up", "down"):
        target = index + (-1 if action == "up" else 1)
        if not 0 <= target < len(scenes):
            raise ValueError("已到达分镜边界。")
        scenes.insert(target, scenes.pop(index))
    elif action == "insert":
        target = index + 1
        scenes.insert(
            target,
            dict(
                title="", characters=[], shot_type="upper body", use_default_outfit=True, bubble=""
            ),
        )
    elif action == "delete":
        scenes.pop(index)
        target = min(index, len(scenes) - 1)
    else:
        raise ValueError("无效的分镜操作。")
    jobs = {j["panel_id"]: j for j in state.get("current_manga_page", [])}
    old_cache = state.get("panel_cache", {})
    cache = {}
    ordered = []
    for pos, scene in enumerate(scenes, 1):
        old = scene.get("id")
        scene["id"] = pos
        if old in jobs:
            ordered.append(
                dict(jobs[old], panel_id=pos, slot_label=f"条漫第 {pos} 张 / 共 {len(scenes)} 张")
            )
        if str(old) in old_cache:
            cache[str(pos)] = old_cache[str(old)]
    state.update(current_storyboard=scenes, current_manga_page=ordered, panel_cache=cache)
    state.pop("page_path", None)
    return target + 1
