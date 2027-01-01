"""Combine generated tags with the selected drawing style."""
import re
from ..config import STYLE_FIELDS, studio


def _tags(*parts: str) -> str:
    unique = {}
    for part in parts:
        for item in re.split(r"[,，;；\n]+", part):
            tag = item.strip().strip("\"'")
            if tag and not re.search(r"[\u4e00-\u9fff]", tag):
                unique.setdefault(tag.lower(), tag)
    return ", ".join(unique.values())


def build_prompts(core: str, preset: str | None = None) -> tuple[str, str]:
    style = studio.styles[preset or studio.active]
    positive = _tags(studio.quality, core, *(style.get(k, "") for k in STYLE_FIELDS))
    return positive, _tags(studio.negative, style.get("negative", ""))
