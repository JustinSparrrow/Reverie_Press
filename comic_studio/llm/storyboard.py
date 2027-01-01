import json
import time
import re
from typing import Any
from ..characters import character_roster
from ..jobs import JobCancelledError
from . import client


class StoryboardError(ValueError):
    """Safe to show in the UI and logs, without any generated content."""


def parse_storyboard_json(text: str) -> list[dict[str, Any]]:
    # Ignore bracketed preambles and consume complete JSON values. A character
    # list inside an object must never become the start of the storyboard.
    start = re.search(r'\[\s*\{|\{\s*"', text)
    if not start:
        raise ValueError("未找到包含分镜对象的 JSON 数组。")
    snippet = text[start.start():]
    decoder = json.JSONDecoder(strict=False)

    def decode(source):
        value, end = decoder.raw_decode(source)
        if isinstance(value, dict):
            for key in ("scenes", "storyboard", "panels"):
                if isinstance(value.get(key), list):
                    value = value[key]
                    break
        # Some models omit the outer brackets and return comma-separated
        # objects or one object per line.
        if isinstance(value, dict):
            value = [value]
            while True:
                sep = re.match(r"(?:\s*,\s*|\s+)(?=\{)", source[end:])
                if not sep:
                    break
                obj, end = decoder.raw_decode(source, end + sep.end())
                value.append(obj)
        if re.search(r'\[\s*\{|\{\s*"', source[end:]):
            raise ValueError("返回了多段分镜数据，无法确定要采用哪一段。")
        return value

    try:
        scenes = decode(snippet)
    except json.JSONDecodeError:
        # Only attempt legacy repairs after a failed parse. Skip quoted strings
        # when removing trailing commas, so dialogue such as “等一下,]” survives.
        repaired = re.sub(r'\\(?!["\\/bfnrtu])', "", snippet)
        repaired = re.sub(r'("(?:[^"\\]|\\.)*")|,\s*(?=[}\]])', r"\1", repaired)
        scenes = decode(repaired)
    if not isinstance(scenes, list) or not scenes or any(not isinstance(s, dict) for s in scenes):
        raise ValueError("分镜必须是非空的 JSON 对象数组。")
    for scene in scenes:
        if not scene.keys() & {"title", "characters", "shot_type", "bubble", "pose_and_expression", "background"}:
            raise ValueError("分镜对象缺少可识别的镜头字段。")
        cast = scene.get("characters", [])
        if not isinstance(cast, list) or not all(isinstance(name, str) for name in cast):
            raise ValueError("分镜 characters 必须是角色名数组。")
        if not isinstance(scene.get("bubble") or "", str):
            raise ValueError("分镜 bubble 必须是文本。")
    return scenes


def generate_storyboard(
    project: dict[str, Any],
    script: str,
    num_scenes: int = 4,
    director_style: str = "",
    focus_hint: str = "",
    job_ctx=None,
) -> list[dict[str, Any]]:
    if num_scenes < 1:
        raise ValueError("分镜数量至少为 1。")
    known_names = "、".join(character_roster(project).keys()) or "（暂无）"
    system_prompt = client.render_template(
        project,
        "director",
        known_names=known_names,
        num_scenes=num_scenes,
        director_style=director_style.strip() or "强画面张力与角色互动",
    )
    focus_line = f"\n【额外镜头偏好】：{focus_hint.strip()}" if focus_hint.strip() else ""
    user_msg = f"请为以下章节设计 {num_scenes} 个分镜：{focus_line}\n\n【章节正文】：\n{script}"

    raw_out = client.generate(project, "board", system_prompt, user_msg, timeout=150.0, job_ctx=job_ctx)
    try:
        scenes = parse_storyboard_json(raw_out)
        if len(scenes) != num_scenes:
            raise ValueError(f"请求 {num_scenes} 张，导演返回 {len(scenes)} 张。")
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            reason = f"JSON 格式错误（第 {exc.lineno} 行，第 {exc.colno} 列）。"
        else:
            reason = str(exc)
        raise StoryboardError(
            f"分镜导演返回的数据无法使用。{reason}已保留原分镜，请重试或减少分镜数量。"
        ) from exc
    for idx, sc in enumerate(scenes, 1):
        sc["id"] = idx
    return scenes


def generate_tags(project, sc, chars_db, sw, sh, extra_visual_note="", api_timeout=35.0, job_ctx=None):
    pid = sc["id"]
    cast_list = sc.get("characters", [])
    shot_type = sc.get("shot_type", "upper body")
    use_default_outfit = bool(sc.get("use_default_outfit", True))
    char_lines = []
    for cname in cast_list:
        if cname in chars_db:
            cinfo = chars_db[cname]
            outfit_note = cinfo.get("outfit", "") if use_default_outfit else "（按分镜描述绘制当前服装）"
            char_lines.append(f"- {cname}: 外貌({cinfo.get('tags', '')}) | 服装({outfit_note})")
        else:
            char_lines.append(
                f"- {cname}: 已知公开作品角色（无本地参考图），请直接输出其标准 Danbooru 英文角色标签"
                "（含作品括号后缀，如 silver wolf (honkai: star rail)）及标志性外观特征。"
                "示例仅表示格式，按实际角色输出。"
            )

    if shot_type in ("close-up", "upper body"):
        crop_rule = f"景别为 {shot_type}：不要输出鞋靴袜子标签。"
    elif shot_type == "cowboy shot":
        crop_rule = "景别为 cowboy shot：不要输出鞋靴标签。"
    else:
        crop_rule = "景别为 full body：完整交代身体比例与环境。"

    sys_prompt = client.render_template(project, "tag_compiler", crop_rule=crop_rule)
    extra_str = f"\n额外视觉微调：{extra_visual_note.strip()}" if extra_visual_note.strip() else ""
    u_msg = (
        f"画幅：{sw}x{sh} ({'横幅' if sw > sh else '竖幅'})\n"
        f"角色参考：\n{chr(10).join(char_lines)}\n\n"
        f"分镜内容：\n{json.dumps(sc, ensure_ascii=False)}{extra_str}\n\n"
        f"请直接输出一行不重复的英文 Danbooru 标签："
    )

    return _request_tags(project, sys_prompt, u_msg, pid, api_timeout, job_ctx=job_ctx)


def _request_tags(project, sys_prompt, u_msg, pid, api_timeout, job_ctx=None):
    last_err: Exception | None = None
    for attempt in range(2):
        if job_ctx is not None:
            job_ctx.check_cancelled()
        try:
            text = client.generate(
                project,
                "compile",
                sys_prompt,
                u_msg,
                frequency_penalty=0.2,
                presence_penalty=0.1,
                timeout=max(api_timeout, 60.0),
                job_ctx=job_ctx,
            )
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
            text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
            text = re.sub(r"^(tags|prompt)\s*[:：]\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\s*\n+\s*", ", ", text).strip(" \"'")
            if text:
                return text
        except JobCancelledError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                time.sleep(1.5)
    raise RuntimeError(f"第 {pid} 格标签编译失败：{last_err or '返回内容为空'}")