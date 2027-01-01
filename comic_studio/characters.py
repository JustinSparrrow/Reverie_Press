"""Character cards, preset overrides and reference images."""
from __future__ import annotations
import shutil
from pathlib import Path
from typing import Any
from PIL import Image
from .config import studio, settings, ensure_dirs


def prepare_ref_image(
    src_path: str | Path,
    save_name: str,
    crop_left_ratio: float | None = None,
) -> str:
    """Copy (and optionally crop left front-view) a character reference image into data/refs/."""
    ensure_dirs()
    src = Path(src_path)
    if not src.exists():
        raise FileNotFoundError(f"参考图不存在：{src}")

    safe_name = (
        "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in save_name).strip("_") or "char"
    )
    out_path = settings.refs_dir / f"{safe_name}_ref.png"

    if crop_left_ratio is not None and 0 < crop_left_ratio < 1:
        img = Image.open(src).convert("RGB")
        w, h = img.size
        img = img.crop((0, 0, int(w * crop_left_ratio), h))
        img.save(out_path)
    else:
        shutil.copy2(src, out_path)

    return str(out_path)


def upsert_character(
    project: dict[str, Any],
    name: str,
    char_type: str = "常驻主角",
    persona: str = "",
    relation: str = "",
    tags: str = "",
    outfit: str = "",
    ref_image: str = "",
    crop_left_ratio: float | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("角色名不能为空。")

    chars = project.setdefault("characters", {})
    old = chars.get(clean_name, {})

    cached_ref = old.get("ref_image")
    if ref_image.strip():
        cached_ref = prepare_ref_image(
            ref_image.strip(), clean_name, crop_left_ratio=crop_left_ratio
        )

    chars[clean_name] = {
        "type": char_type.strip() or old.get("type", "常驻主角"),
        "persona": persona.strip() or old.get("persona", ""),
        "relation": relation.strip() or old.get("relation", ""),
        "tags": tags.strip() or old.get("tags", ""),
        "outfit": outfit.strip() or old.get("outfit", ""),
        "ref_image": cached_ref,
    }
    return chars[clean_name]


def character_roster(project: dict) -> dict:
    """Merge shared presets with per-story cards without copying presets into the save."""
    cards = {}
    for name, preset in studio.roster.items():
        card = dict(preset)
        if card.get("ref_image"):
            card["ref_image"] = str(settings.refs_dir / card["ref_image"])
        cards[name] = card
    # Keep visual overrides separate. Inherit missing writing fields at read time
    # so editing the shared preset also updates older stories.
    for name, saved in project.get("characters", {}).items():
        card = dict(saved)
        preset = cards.get(name, {})
        for field in ("persona", "relation"):
            if not (card.get(field) or "").strip():
                card[field] = preset.get(field) or ""
        cards[name] = card
    return cards


def import_references(folder: Path) -> None:
    """Copy only matching filenames without overwriting any references."""
    if not folder.is_dir():
        raise FileNotFoundError(f"找不到目录：{folder}")
    settings.refs_dir.mkdir(parents=True, exist_ok=True)
    for card in studio.roster.values():
        filename = card.get("ref_image")
        if not filename:
            continue
        src, dest = folder / filename, settings.refs_dir / filename
        if dest.exists() or not src.is_file():
            continue
        with Image.open(src) as image:
            image.load()
        with src.open("rb") as source, dest.open("xb") as target:
            shutil.copyfileobj(source, target)


def resolve_reference(job: dict) -> str | None:
    """Refresh preset paths and cache front views only when a render needs them."""
    name = job.get("preset_name")
    if not name:
        return job.get("recommended_ref_path")
    preset = studio.roster.get(name, {})
    filename = preset.get("ref_image")
    if not filename:
        return None
    source = settings.refs_dir / filename
    if not source.is_file():
        print(f"缺少 {name} 的参考图 {source}，本格仅使用文字标签。")
        return None
    ratio = preset.get("crop_left")
    if not ratio:
        return str(source)
    folder = settings.refs_dir / ".cache"
    folder.mkdir(exist_ok=True)
    cached = folder / f"{source.name}.{ratio}.png"
    if not cached.exists() or cached.stat().st_mtime_ns < source.stat().st_mtime_ns:
        with Image.open(source) as image:
            image.crop((0, 0, max(1, int(image.width * ratio)), image.height)).convert("RGB").save(
                cached
            )
    return str(cached)


def reference_scale(cast: list, outfit: bool, path: str | None) -> float:
    if not path or not cast:
        return 0.0
    if len(cast) > 1:
        return studio.weights["multi"]
    return studio.weights["default_outfit" if outfit else "custom_outfit"]


def upload_reference(name, project, stream):
    card = studio.roster.get(name, {})
    if not card.get("ref_image") or name in project.get("characters", {}):
        raise ValueError("请检查常驻角色配置或同名故事角色")
    dest = settings.refs_dir / card["ref_image"]
    with Image.open(stream) as im:
        if im.format not in {"WEBP", "PNG", "JPEG"} or im.width * im.height > 25000000:
            raise ValueError("请选择 2500 万像素以内的 WebP、PNG 或 JPEG")
        im.load()
    stream.seek(0)
    dest.parent.mkdir(exist_ok=True, parents=True)
    with dest.open("xb") as out:
        shutil.copyfileobj(stream, out)
