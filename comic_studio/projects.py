"""Project index and one-time import of the single-story workspace."""
import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from threading import RLock
from uuid import uuid4

from . import config

lock = RLock()


def _save_json(target: Path, data: dict) -> Path:
    """Keep the previous save intact if serialization or replacement fails."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        path = Path(tmp.name)
    try:
        with path.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)
    return target


def _index_path():
    return config.settings.data_dir / "workspace.json"


def directory(project_id):
    if not isinstance(project_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", project_id):
        raise ValueError("无效的作品标识。")
    root = config.settings.data_dir / "projects"
    folder = root / project_id
    if folder.resolve().parent != root.resolve():
        raise ValueError("无效的作品目录。")
    return folder


def _publish(key, story=None):
    """Stage the entire directory before making it visible to the index."""
    settings = config.settings
    folder = directory(key)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage = Path(tmp) / "project"
        chapters = stage / "comic_chapters"
        chapters.mkdir(parents=True)
        session = stage / "session_state.json"
        if story is None:
            shutil.copy2(settings.story_save_path, stage / "story_save.json")
            if settings.session_state_path.is_file():
                shutil.copy2(settings.session_state_path, session)
            old = settings.data_dir / "comic_chapters"
            if old.is_dir():
                shutil.copytree(old, chapters, dirs_exist_ok=True)
        else:
            _save_json(stage / "story_save.json", story)
        if not session.exists():
            _save_json(session, {} if story is None else {"active_chapter_key": "draft"})
        (settings.output_dir / key).mkdir(parents=True, exist_ok=True)
        stage.rename(folder)


def workspace():
    with lock:
        path = _index_path()
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8-sig"))
        settings = config.settings
        root = settings.data_dir / "projects"
        ids = sorted(p.name for p in root.glob("*") if (p / "story_save.json").is_file())
        if not ids and settings.story_save_path.is_file():
            _publish("legacy")
            ids.append("legacy")
        index = {"projects": ids, "active_project_id": ids[0] if ids else None}
        _save_json(path, index)
        return index


def active_id():
    return workspace()["active_project_id"]


def create(story):
    with lock:
        index = workspace()
        key = uuid4().hex
        _publish(key, story)
        index["projects"].append(key)
        index["active_project_id"] = key
        try:
            _save_json(_index_path(), index)
        except OSError:
            # Only this newly staged, still empty project failed to publish.
            directory(key).rename(config.settings.data_dir / ("unindexed-" + key))
            raise
        return key


def switch(key):
    with lock:
        index = workspace()
        if key not in index["projects"] or not (directory(key) / "story_save.json").is_file():
            raise ValueError("找不到指定作品。")
        index["active_project_id"] = key
        _save_json(_index_path(), index)


def remove(key):
    """Move only this project's own directories to trash. Keep legacy originals."""
    with lock:
        index = workspace()
        ids = index["projects"]
        if key not in ids:
            raise ValueError("找不到指定作品。")
        ids.remove(key)
        if index["active_project_id"] == key:
            index["active_project_id"] = ids[0] if ids else None
        moved = []
        try:
            for source, trash in (
                (directory(key), config.settings.data_dir / "trash"),
                (config.settings.output_dir / key, config.settings.output_dir / ".trash"),
            ):
                if source.exists():
                    trash.mkdir(parents=True, exist_ok=True)
                    dest = trash / key
                    source.rename(dest)
                    moved.append((source, dest))
            _save_json(_index_path(), index)
        except Exception:
            for source, dest in reversed(moved):
                dest.rename(source)
            raise


def listing():
    with lock:
        index = workspace()
        items = []
        for key in index["projects"]:
            folder = directory(key)
            path = folder / "story_save.json"
            story = json.loads(path.read_text(encoding="utf-8-sig"))
            files = [path, folder / "session_state.json", *folder.glob("comic_chapters/*.json")]
            modified = max(p.stat().st_mtime for p in files if p.is_file())
            items.append(dict(
                project_id=key,
                title=story["project_title"],
                world_setting=story.get("world_setting", "")[:120],
                content_scale=story.get("content_scale", ""),
                scale_name=config.studio.content_scale(story)[0],
                chapter_count=len(story.get("chapters", [])),
                updated_at=datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M:%S"),
                cover=None,
                active=key == index["active_project_id"],
            ))
        return {"active_project_id": index["active_project_id"], "projects": items}


def _trash_paths(key):
    settings = config.settings
    target = directory(key)
    pairs = (
        (settings.data_dir / "trash" / key, target),
        (settings.output_dir / ".trash" / key, settings.output_dir / key),
    )
    for source, dest in pairs:
        if source.resolve() != source.parent.resolve() / key or source.is_symlink():
            raise ValueError("无效的回收目录。")
    return pairs


def trashed_projects():
    with lock:
        result = []
        for file in (config.settings.data_dir / "trash").glob("*/story_save.json"):
            key = file.parent.name
            try:
                paths = _trash_paths(key)
                story = json.loads(file.read_text(encoding="utf-8-sig"))
                result.append(dict(
                    project_id=key, title=story["project_title"],
                    chapter_count=len(story.get("chapters", [])),
                    updated_at=story.get("updated_at", ""),
                    blocked=any(dest.exists() for _, dest in paths),
                ))
            except (OSError, ValueError, KeyError, TypeError):
                result.append(dict(project_id=key, title="备份无法读取", blocked=True))
        return result


def restore(key):
    with lock:
        index = workspace()
        pairs = _trash_paths(key)
        story_path = pairs[0][0] / "story_save.json"
        if not story_path.is_file():
            raise FileNotFoundError("作品备份不存在。")
        story = json.loads(story_path.read_text(encoding="utf-8-sig"))
        if not isinstance(story, dict) or not story.get("project_title"):
            raise ValueError("无法读取作品备份。")
        if key in index["projects"] or any(p.exists() or p.is_symlink() for _, p in pairs):
            raise FileExistsError("作品标识或输出目录已被占用，未覆盖任何文件。")
        moved = []
        try:
            for source, dest in pairs:
                if source.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    source.rename(dest)
                    moved.append((source, dest))
            index["projects"].append(key)
            if not index["active_project_id"]:
                index["active_project_id"] = key
            _save_json(_index_path(), index)
        except Exception:
            for source, dest in reversed(moved):
                dest.rename(source)
            raise
        return dict(project_id=key, title=story["project_title"])
