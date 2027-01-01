"""Remove only verified trash entries and their unshared local outputs."""
import hashlib
import json
import shutil
from pathlib import Path

from . import config, projects, storage

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}


def listing():
    with projects.lock:
        books = projects.trashed_projects()
        chapters = storage.trashed_chapters()
        active = projects.active_id()
        # Bind confirmations to the displayed workspace and visible backup set.
        stamps = []
        for book in books:
            folder = config.settings.data_dir / "trash" / book["project_id"]
            stamps.append((folder.name, folder.stat().st_ctime_ns, folder.stat().st_mtime_ns))
        snapshot = [active, sorted(stamps), [item["backup_id"] for item in chapters]]
        revision = hashlib.sha256(json.dumps(snapshot).encode()).hexdigest()
        return dict(projects=books, chapters=chapters, active_project_id=active, revision=revision)


def _plain(path):
    # Also reject Windows junctions and indirect paths through a linked parent.
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("无法安全处理链接目录或文件。")
    return path


def _entries(root):
    """Fail closed on inaccessible directories instead of skipping possible references."""
    _plain(root)
    if root.exists():
        for path in root.iterdir():
            _plain(path)
            yield path
            if path.is_dir():
                yield from _entries(path)


def _references(value, refs, images):
    """Recognize version history, exports, character references and legacy caches."""
    if isinstance(value, list):
        for item in value:
            _references(item, refs, images)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "panel_cache" and isinstance(item, dict):
                for old in item.values():
                    if isinstance(old, str) and old:
                        images.add(Path(old).resolve())
            if key in ("ref_image", "recommended_ref_path") and isinstance(item, str) and item:
                refs.add(Path(item).resolve())
            if key in ("raw_path", "page_path", "path") and isinstance(item, str) and item:
                images.add(Path(item).resolve())
            _references(item, refs, images)


def _targets(view, kind, item_id):
    roots = {}
    live = set(projects.workspace()["projects"])
    for book in view["projects"]:
        key = book["project_id"]
        if kind is None or (kind == "projects" and key == item_id):
            if key in live:
                raise ValueError("目标仍在书架中。")
            folder = projects._trash_paths(key)[0][0]
            roots[_plain(folder)] = key
    for chapter in view["chapters"]:
        key = chapter["backup_id"]
        if kind is None or (kind == "chapters" and key == item_id):
            folder, _, _ = storage._chapter_backup(key)
            roots[_plain(folder)] = None
    if not roots:
        raise FileNotFoundError("回收站项目不存在。")
    return roots


def _plan(roots):
    cfg = config.settings
    refs_dir = cfg.refs_dir.resolve()
    output = cfg.output_dir.resolve()
    protected = {p.resolve() for p in refs_dir.rglob("*") if p.is_file()}
    candidates = {}
    metadata = []
    directories = set(roots)
    # Never follow an image path from a backup into another project's output folder.
    for folder, key in roots.items():
        if folder.is_relative_to(refs_dir) or refs_dir.is_relative_to(folder):
            raise ValueError("回收目录与共享参考图目录重叠。")
        if key:
            moved = _plain(output / ".trash" / key)
            if moved.is_dir():
                directories.add(moved)
                for image in moved.iterdir():
                    if image.suffix.lower() in IMAGE_TYPES and _plain(image).is_file():
                        # JSON paths still refer to the pre-deletion location.
                        candidates[image] = output / key / image.name

    legacy = {cfg.session_state_path, cfg.story_save_path, cfg.data_dir / "story_save.json"}
    files = {p for p in legacy if p.is_file()}
    for subdir in ("projects", "trash", "comic_chapters"):
        files.update(_entries(cfg.data_dir / subdir))
    for file in files:
        owner = next((parent for parent in file.parents if parent in roots), None)
        if file.is_dir():
            if owner:
                directories.add(file)
            continue
        if file.suffix.lower() != ".json":
            if owner:
                raise ValueError("备份目录存在未知文件。")
            continue
        doc = json.loads(file.read_text(encoding="utf-8-sig"))
        images = set()
        _references(doc, protected, images)
        if owner is None:
            protected.update(images)
            continue
        metadata.append(file)
        if roots[owner] is None:
            own_output = output / projects.active_id()
            for image in images:
                if image.parent == own_output and image.suffix.lower() in IMAGE_TYPES and image.is_file():
                    candidates[image] = image
    removable = []
    shared = []
    for image, original in candidates.items():
        if image.is_relative_to(refs_dir) or original.is_relative_to(refs_dir):
            continue
        if original.resolve() in protected:
            # Soft deletion moved this PNG, but a surviving chapter uses its old path.
            if image != original and not original.exists():
                shared.append((image, _plain(original)))
        elif image not in protected:
            removable.append(image)
    return metadata, directories, removable, shared, len(candidates) - len(removable)


def purge(kind, item_id, revision, project_id):
    with projects.lock:
        view = listing()
        if project_id != view["active_project_id"] or revision != view["revision"]:
            raise FileExistsError("作品或回收站内容已变化，请刷新页面后重新确认。")
        roots = _targets(view, kind, item_id)
        metadata, directories, images, shared, kept = _plan(roots)
        for source, original in shared:
            original.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as src, original.open("xb") as dest:
                shutil.copyfileobj(src, dest)
        for path in images + metadata:
            _plain(path).unlink()
        for folder in sorted(directories, key=lambda p: len(p.parts), reverse=True):
            if not any(folder.iterdir()):
                folder.rmdir()
        return dict(deleted=len(roots), removed_images=len(images), retained_images=kept)
