"""Local JSON persistence for story project, character roster, and session state."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


from .config import ensure_dirs
from .projects import _save_json
from . import chapters, projects
import re


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def project_dir():
    return projects.directory(projects.active_id())


def story_path():
    return project_dir() / "story_save.json"


def session_path():
    return project_dir() / "session_state.json"


def load_story(path: Path | None = None) -> dict[str, Any]:
    target = path or (story_path() if projects.active_id() else None)
    if not target or not target.exists():
        raise FileNotFoundError(f"找不到存档文件：{target}。请先运行 `python -m comic_studio.cli init` 初始化项目。")
    with target.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_story(project: dict[str, Any], path: Path | None = None) -> Path:
    ensure_dirs()
    target = path or story_path()
    project["updated_at"] = _now()
    return _save_json(target, project)


def init_story(
    title: str,
    world_setting: str = "",
    style_guide: str = "",
    path: Path | None = None,
    *,
    content_scale: str = "",
    custom_scale: bool = False,
    new: bool = False,
) -> dict[str, Any]:
    target = path or (story_path() if projects.active_id() and not new else None)
    if target and target.exists():
        project = load_story(target)
        project["project_title"] = title.strip() or project.get("project_title", "未命名项目")
        if world_setting.strip():
            project["world_setting"] = world_setting.strip()
        if style_guide.strip():
            project["style_guide"] = style_guide.strip()
    else:
        project = {
            "project_title": title.strip() or "未命名项目",
            "world_setting": world_setting.strip(),
            "style_guide": style_guide.strip(),
            "characters": {},
            "chapters": [],
            "updated_at": _now(),
        }
    if content_scale.strip():
        if project.get("content_scale") and project["content_scale"] != content_scale:
            raise ValueError("作品内容尺度已锁定，不能修改。")
        if not project.get("content_scale"):
            project["content_scale"] = content_scale
            if custom_scale:
                project["custom_scale"] = True
    if target:
        save_story(project, target)
    else:
        projects.create(project)
    return project


# Reads may arrive concurrently from the queue, the UI and image requests.
_session_lock = projects.lock


def _path(key):
    if not isinstance(key, str) or not re.fullmatch(r"draft|ch_[1-9][0-9]*", key):
        raise ValueError("无效的漫画章节标识。")
    return project_dir() / "comic_chapters" / f"{key}.json"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def _write_doc(doc):
    path = _path(doc["chapter_key"])
    previous = _read(path)
    previous.pop("updated_at", None)
    if previous != doc:
        _save_json(path, {**doc, "updated_at": _now()})


def _titles(state):
    return chapters.catalog(_read(story_path()) if projects.active_id() else {}, state)


def _doc(key, titles):
    if not isinstance(key, str) or key not in titles:
        raise ValueError("找不到指定的漫画章节。")
    raw = _read(_path(key)) if projects.active_id() else {}
    return chapters.open_document(raw, key, titles[key])


def _finish_archive(global_state, titles):
    # The pending key is written before story_save.json. Retrying after a crash
    # is safe even if the chapter file has already been written.
    key = global_state.pop("pending_archive")
    if key in titles:
        draft = _path("draft")
        if not _path(key).exists():
            doc = _doc("draft", titles)
            doc.update(chapter_key=key, chapter_num=titles[key][0], title=titles[key][1])
            doc.pop("updated_at", None)
            _write_doc(doc)
        draft.unlink(missing_ok=True)
        chapters.clear_draft(global_state)
        global_state["active_chapter_key"] = key
    _save_json(session_path(), global_state)


def _globals():
    if not projects.active_id():
        return {"active_chapter_key": "draft"}
    path = session_path()
    state = _read(path)
    if "pending_archive" in state:
        _finish_archive(state, _titles(state))
    if state.get("active_chapter_key") and not chapters.LOCAL.intersection(state):
        return state
    titles = _titles(state)
    key = chapters.legacy_key(state, titles)
    if chapters.LOCAL.intersection(state):
        # Write the full chapter first, before removing any legacy session data.
        doc = chapters.document(state, key, titles[key])
        old = _read(_path(key))
        old.pop("updated_at", None)
        if (
            old
            and old != doc
            and any(
                old.get(field)
                for field in ("storyboard", "manga_page", "panel_cache", "exports", "page_path")
            )
        ):
            # A restored old session may coexist with a newer chapter. Preserve both.
            _save_json(
                _path(key).with_suffix(
                    ".legacy-" + datetime.now().strftime("%Y%m%d%H%M%S%f") + ".json"
                ),
                doc,
            )
        else:
            _write_doc(doc)
    state = chapters.globals_only(state)
    if state.get("draft_archived") and len(titles) > 1:
        archived_text = state.get("draft_script", "").strip()
        if not archived_text or any(
            ch.get("script", "").strip() == archived_text
            for ch in _read(story_path()).get("chapters", [])
        ):
            chapters.clear_draft(state)
        else:
            state["draft_archived"] = False
    state["active_chapter_key"] = key
    if path.exists() or story_path().exists():
        for archived, metadata in titles.items():
            if archived != "draft" and not _path(archived).exists():
                _write_doc(chapters.document({}, archived, metadata))
        _save_json(path, state)
    return state


def load_session():
    with _session_lock:
        state = _globals()
        state["project_id"] = projects.active_id()
        return chapters.bind(state, _doc(state["active_chapter_key"], _titles(state)))


def for_chapter(state, key):
    if key == state.get("active_chapter_key", "draft"):
        return state
    return chapters.bind(state, _doc(key, _titles(state)))


def save_session(state):
    with _session_lock:
        if "project_id" in state and state["project_id"] != projects.active_id():
            raise ValueError("作品已切换，请刷新页面。")
        key = state.get("active_chapter_key", "draft")
        titles = _titles(state)
        if key not in titles:
            raise ValueError("漫画章节已不存在。")
        _write_doc(chapters.document(state, key, titles[key]))
        pointer = dict(chapters.globals_only(state), active_chapter_key=key)
        pointer.pop("project_id", None)
        if _read(session_path()) != pointer:
            _save_json(session_path(), pointer)
        return session_path()


def archive_story(project, state):
    with _session_lock:
        key = f"ch_{project['chapters'][-1]['chapter_num']}"
        if _path(key).exists():
            raise ValueError("目标章节已有独立存档，未覆盖。")
        pointer = chapters.globals_only(state)
        pointer.pop("project_id", None)
        pointer["pending_archive"] = key
        _save_json(session_path(), pointer)
        save_story(project)
        _finish_archive(pointer, chapters.catalog(project, pointer))


def list_chapters():
    with _session_lock:
        state = _globals()
        titles = _titles(state)
        return {
            "active_chapter_key": state["active_chapter_key"],
            "chapters": [chapters.summary(_doc(key, titles)) for key in titles],
        }


def switch_chapter(key):
    with _session_lock:
        if not projects.active_id():
            raise ValueError("请先创建作品。")
        state = _globals()
        titles = _titles(state)
        doc = _doc(key, titles)
        if not _path(key).exists():
            _write_doc(chapters.document({}, key, titles[key]))
            doc = _doc(key, titles)
        state["active_chapter_key"] = key
        _save_json(session_path(), state)
        return doc


def archived_chapter(number):
    with _session_lock:
        _globals()  # Finish any interrupted archive before looking up the chapter.
        project = load_story()
        for chapter in project["chapters"]:
            if chapter["chapter_num"] == number:
                return project, chapter
        raise LookupError("找不到该归档章节。")


def update_chapter(number, changes):
    with _session_lock:
        project, chapter = archived_chapter(number)
        path = _path(f"ch_{number}")
        old = _read(path)
        doc = dict(old)
        if "title" in changes and changes["title"] != chapter.get("title"):
            doc["title"] = changes["title"]
        if changes.get("script", chapter.get("script")) != chapter.get("script") and old.get("storyboard"):
            doc["board_stale"] = True
        chapter.update(changes)
        sync = bool(old) and doc != old
        if sync:
            _save_json(path, dict(doc, updated_at=_now()))
        try:
            save_story(project)
        except Exception:
            if sync:
                _save_json(path, old)
            raise
        return chapter


def delete_chapter(number):
    with _session_lock:
        project, chapter = archived_chapter(number)
        state = _globals()
        key = f"ch_{number}"
        path = _path(key)
        backup = project_dir() / "deleted_chapters" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        _save_json(backup / "chapter.json", chapter)
        project["chapters"].remove(chapter)
        active = state["active_chapter_key"] == key
        if active:
            _save_json(session_path(), dict(state, active_chapter_key="draft"))
        try:
            if path.exists():
                path.rename(backup / path.name)
            save_story(project)
        except Exception:
            if (backup / path.name).exists():
                (backup / path.name).rename(path)
            if active:
                _save_json(session_path(), state)
            raise
        return "draft" if active else state["active_chapter_key"]


def _chapter_backup(backup_id):
    if not isinstance(backup_id, str) or not re.fullmatch(r"[0-9]{8}_[0-9]{6}_[0-9]{6}", backup_id):
        raise ValueError("无效的章节备份标识。")
    root = project_dir() / "deleted_chapters"
    folder = root / backup_id
    if folder.resolve() != root.resolve() / backup_id or folder.is_symlink():
        raise ValueError("无效的章节备份目录。")
    if not (folder / "chapter.json").is_file():
        raise FileNotFoundError("找不到章节备份。")
    chapter = _read(folder / "chapter.json")
    if (not isinstance(chapter, dict) or type(chapter.get("chapter_num")) is not int
            or chapter["chapter_num"] < 1 or not chapter.get("title")
            or not isinstance(chapter.get("script"), str)):
        raise ValueError("章节备份不完整。")
    source = folder / f"ch_{chapter['chapter_num']}.json"
    doc = _read(source)
    if not isinstance(doc, dict):
        raise ValueError("无法读取漫画备份。")
    return folder, chapter, doc


def _restore_number(project, original):
    # A detached chapter JSON still owns its number, even without an archive entry.
    used = {int(ch["chapter_num"]) for ch in project["chapters"]}
    number = original
    while number in used or _path(f"ch_{number}").exists():
        number = max(max(used, default=0) + 1, number + 1)
    return number


def trashed_chapters():
    with _session_lock:
        if not projects.active_id():
            return []
        project = load_story()
        items = []
        for file in sorted((project_dir() / "deleted_chapters").glob("*/chapter.json"), reverse=True):
            key = file.parent.name
            try:
                _, chapter, doc = _chapter_backup(key)
                number = chapter["chapter_num"]
                items.append(dict(
                    backup_id=key, title=chapter["title"], chapter_num=number,
                    restore_num=_restore_number(project, number),
                    deleted_at=datetime.strptime(key, "%Y%m%d_%H%M%S_%f").strftime("%Y-%m-%d %H:%M:%S"),
                    storyboard_count=len(doc.get("storyboard", [])),
                    summary=chapter.get("summary", ""),
                ))
            except (ValueError, OSError, TypeError):
                items.append(dict(backup_id=key, title="备份无法读取", blocked=True))
        return items


def restore_chapter(backup_id, project_id):
    with _session_lock:
        if not project_id or project_id != projects.active_id():
            raise ValueError("作品已切换，请刷新回收站。")
        _globals()
        project = load_story()
        folder, chapter, doc = _chapter_backup(backup_id)
        original = chapter["chapter_num"]
        number = _restore_number(project, original)
        key = f"ch_{number}"
        target = _path(key)
        chapter["chapter_num"] = number
        project["chapters"].append(chapter)
        project["chapters"].sort(key=lambda ch: ch["chapter_num"])
        if not doc:
            doc = chapters.document({}, key, (number, chapter["title"]))
        doc.update(chapter_num=number, chapter_key=key, title=chapter["title"], updated_at=_now())
        # Retain the original snapshot outside the recycle list for rollback.
        restored = project_dir() / "restored_chapters" / backup_id
        restored.parent.mkdir(exist_ok=True)
        target.parent.mkdir(exist_ok=True)
        if restored.exists():
            raise FileExistsError("该备份已经恢复。")
        out = target.open("x", encoding="utf-8")
        try:
            with out:
                json.dump(doc, out, ensure_ascii=False, indent=2)
            folder.rename(restored)
            try:
                save_story(project)
            except Exception:
                restored.rename(folder)
                raise
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return dict(original_num=original, chapter_num=number, chapter_key=key, title=chapter["title"])
