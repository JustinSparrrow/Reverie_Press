"""Project configuration loaded from environment variables / .env."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _resolve_path(value: str, default_rel: str) -> Path:
    raw = (value or "").strip() or default_rel
    p = Path(raw)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


@dataclass(frozen=True)
class Settings:
    project_root: Path = PROJECT_ROOT
    prompts_dir: Path = PROJECT_ROOT / "prompts"
    data_dir: Path = PROJECT_ROOT / "data"
    refs_dir: Path = PROJECT_ROOT / "data" / "refs"
    state_dir: Path = PROJECT_ROOT / "data"

    # LLM (OpenAI-compatible / Venice)
    venice_api_key: str = os.getenv("VENICE_API_KEY", "").strip()
    venice_base_url: str = os.getenv("VENICE_BASE_URL", "https://api.venice.ai/api/v1").strip()
    venice_model: str = os.getenv("VENICE_MODEL", "venice-uncensored").strip()

    # Remote Colab GPU Server
    gpu_server_url: str = os.getenv("GPU_SERVER_URL", "").strip().rstrip("/")
    gpu_server_api_key: str = os.getenv("GPU_SERVER_API_KEY", "").strip()

    # File paths
    story_save_path: Path = _resolve_path(os.getenv("STORY_SAVE_PATH", ""), "data/story_save.json")
    session_state_path: Path = PROJECT_ROOT / "data" / "session_state.json"
    output_dir: Path = _resolve_path(os.getenv("OUTPUT_DIR", ""), "outputs/manga")
    font_path: str = os.getenv("FONT_PATH", "").strip()


STYLE_FIELDS = ("lineart", "coloring", "colors", "details", "lighting")


def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"无法读取 {path}：{exc}") from exc
    keys = {
        "active_style",
        "styles",
        "quality_prefix",
        "negative_prompt",
        "generation",
        "characters",
        "layout",
        "roster",
    }
    if isinstance(data, dict):
        data.setdefault("roster", {})
        data.setdefault("extra_tags", {})
        data.setdefault("focus_presets", {})
        data.setdefault("content_scales", {})
        data.setdefault("tone_levels", {})
        data.setdefault("active_tone_level", "")
        data.setdefault(
            "story",
            {
                "chapter_length": "1500~2200字",
                "recent": 1,
                "num_scenes": 4,
                "director_style": "",
                "character_type": "常驻主角",
                "seed_offset": 13,
            },
        )
    return _section(
        data,
        "顶层",
        keys
        | {
            "story",
            "extra_tags",
            "content_scales",
            "tone_levels",
            "active_tone_level",
            "focus_presets",
        },
    )


def _section(data, name, keys):
    if not isinstance(data, dict) or data.keys() != keys:
        raise ValueError(f"studio.yaml 的 {name} 需要以下字段：{', '.join(sorted(keys))}")
    return data


def _check_numbers(name, data, bounds, integers=()):
    for key, minimum in bounds.items():
        value = data[key]
        types = (int,) if key in integers else (int, float)
        if type(value) not in types or not math.isfinite(value) or value < minimum:
            raise ValueError(
                f"studio.yaml 的 {name}.{key} 必须是 ≥ {minimum} 的有效{'整数' if key in integers else '数值'}"
            )


class StudioConfig:
    def __init__(self, folder: Path):
        data = _read(folder / "studio.yaml")
        fields = {
            "chapter_length",
            "recent",
            "num_scenes",
            "director_style",
            "character_type",
            "seed_offset",
        }
        self.story = _section(data["story"], "story", fields)
        _check_numbers("story", self.story, dict(recent=0, num_scenes=1, seed_offset=0), fields)
        if not all(
            isinstance(self.story[k], str)
            for k in ("chapter_length", "director_style", "character_type")
        ):
            raise ValueError("story 篇幅、导演风格、角色类型应为文字")
        self.tone_levels = data["tone_levels"] or {}
        self.active_tone_level = data["active_tone_level"] or ""
        if not isinstance(self.tone_levels, dict):
            raise ValueError("tone_levels 需要档位映射")
        for key, level in self.tone_levels.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(level, dict):
                raise ValueError("叙事档位须为非空文本标识和字段映射")
            for field in (
                "name",
                "planner_rule",
                "scriptwriter_rule",
                "director_rule",
                "compiler_rule",
            ):
                if not isinstance(level.get(field, ""), str):
                    raise ValueError(f"tone_levels.{key}.{field} 应为文字")
            level["name"] = level.get("name") or key
        if not isinstance(self.active_tone_level, str) or (
            self.active_tone_level and self.active_tone_level not in self.tone_levels
        ):
            raise ValueError("active_tone_level 需对应 tone_levels 中的档位")
        self.content_scales = data["content_scales"]
        if not isinstance(self.content_scales, dict):
            raise ValueError("studio.yaml 的 content_scales 应为尺度映射")
        for key, entry in self.content_scales.items():
            if not isinstance(key, str) or not key.strip() or key == "custom":
                raise ValueError("内容尺度标识须为非空文本，custom 为保留值")
            _section(entry, f"content_scales.{key}", {"name", "description"})
            for field, value in entry.items():
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"content_scales.{key}.{field} 应为非空文本")

        self.focus_presets = data["focus_presets"]
        if not isinstance(self.focus_presets, dict) or not all(
            isinstance(text, str) and text.strip()
            for pair in self.focus_presets.items()
            for text in pair
        ):
            raise ValueError("focus_presets 需要非空的镜头预设名称和描述文本")
        self.extra_tags = data["extra_tags"]
        if not isinstance(self.extra_tags, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in self.extra_tags.items()
        ):
            raise ValueError("extra_tags 需要名称到英文标签的映射")
        self.roster = data["roster"]
        if not isinstance(self.roster, dict):
            raise ValueError("studio.yaml 的 roster 应为角色映射，清空时填 {}")
        for name, card in self.roster.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(card, dict):
                raise ValueError(f"studio.yaml 角色格式有误：{name}")
            for field in ("persona", "relation"):
                if card.get(field) is None:
                    card[field] = ""
            for key, value in card.items():
                if key == "crop_left":
                    if type(value) not in (int, float) or not 0 < value < 1:
                        raise ValueError(f"{name}.crop_left 应在 0 和 1 之间")
                elif key not in {
                    "type",
                    "tags",
                    "outfit",
                    "persona",
                    "relation",
                    "ref_image",
                } or not isinstance(value, str):
                    raise ValueError(f"studio.yaml 角色字段格式有误：{name}.{key}")
            ref = card.get("ref_image")
            if ref and Path(ref).name != ref:
                raise ValueError(f"{name}.ref_image 只填写 data/refs 内的文件名")
        self.styles = data["styles"]
        self.active = data["active_style"]
        self.quality = data["quality_prefix"]
        self.negative = data["negative_prompt"]
        if (
            not isinstance(self.styles, dict)
            or not isinstance(self.active, str)
            or self.active not in self.styles
        ):
            raise ValueError("studio.yaml 的 active_style 必须对应已有的画风名称")
        if not all(isinstance(x, str) for x in (self.quality, self.negative)):
            raise ValueError("studio.yaml 的 quality_prefix 和 negative_prompt 必须是字符串")
        for key, style in self.styles.items():
            if (
                not isinstance(key, str)
                or not isinstance(style, dict)
                or not style.get("name")
                or not all(isinstance(v, str) for v in style.values())
                or style.keys() - {*STYLE_FIELDS, "name", "negative"}
                or not any(style.get(k) for k in STYLE_FIELDS)
            ):
                raise ValueError(f"studio.yaml 画风 {key} 配置错误，请检查 name 和绘画字段，空字符串用双引号")

        bounds = dict(steps=1, cfg=0, seed=-1, ip_mult=0)
        self.generation = _section(data["generation"], "generation", set(bounds))
        _check_numbers("generation", self.generation, bounds, ("steps", "seed"))
        weights = dict(default_outfit=0, custom_outfit=0, multi=0)
        self.weights = _section(data["characters"], "characters", set(weights))
        _check_numbers("characters", self.weights, weights)
        sizes = dict(page_w=1, margin_x=0, margin_y=0, col_gutter=0, row_gutter=0, border_w=0)
        layout = self.layout = _section(data["layout"], "layout", {*sizes, "mode"})
        _check_numbers("layout", layout, sizes, sizes)
        if layout["mode"] not in ("vertical", "horizontal", "none"):
            raise ValueError("studio.yaml 的 layout 的 mode 只能是 vertical、horizontal 或 none")
        if layout["page_w"] - 2 * layout["margin_x"] - layout["col_gutter"] < 2:
            raise ValueError("studio.yaml 的 layout 页宽不足，请减小左右边距或列间距")

    def tone_key(self, project):
        key = project.get("active_tone_level")
        return key if key in self.tone_levels else self.active_tone_level

    def content_scale(self, project):
        """Resolve a locked preset ID or a legacy free-text scale."""
        key = project.get("content_scale")
        if not key:
            return "", ""
        if not project.get("custom_scale") and key in self.content_scales:
            entry = self.content_scales[key]
            return entry["name"], entry["description"]
        return "自定义尺度", key


settings = Settings()
studio = StudioConfig(PROJECT_ROOT / "config")


def ensure_dirs() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.refs_dir.mkdir(parents=True, exist_ok=True)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    settings.story_save_path.parent.mkdir(parents=True, exist_ok=True)
