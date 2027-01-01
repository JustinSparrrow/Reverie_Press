"""OpenAI-compatible transport with requests fallback, streaming, reasoning split, and cancellation."""
import json
import re
import threading
from typing import Any, Callable
from ..config import settings, studio
from ..jobs import JobCancelledError


OPEN_THINK = "<think>"
CLOSE_THINK = "</think>"


def _partial_tag_len(text: str, tag: str) -> int:
    max_check = min(len(text), len(tag) - 1)
    for size in range(max_check, 0, -1):
        if text.endswith(tag[:size]):
            return size
    return 0


class _ThinkSplitter:
    """Lightweight state machine splitting <think>...</think> from normal content."""

    def __init__(self, emit: Callable[[str, str], None]) -> None:
        self._emit = emit
        self._in_think = False
        self._buf = ""

    def feed(self, text: str) -> None:
        if not text:
            return
        self._buf += text
        while self._buf:
            if not self._in_think:
                idx = self._buf.find(OPEN_THINK)
                if idx != -1:
                    if idx > 0:
                        self._emit("content", self._buf[:idx])
                    self._buf = self._buf[idx + len(OPEN_THINK):]
                    self._in_think = True
                    continue
                keep = _partial_tag_len(self._buf, OPEN_THINK)
                safe = len(self._buf) - keep
                if safe > 0:
                    self._emit("content", self._buf[:safe])
                    self._buf = self._buf[safe:]
                break
            else:
                idx = self._buf.find(CLOSE_THINK)
                if idx != -1:
                    if idx > 0:
                        self._emit("reasoning", self._buf[:idx])
                    self._buf = self._buf[idx + len(CLOSE_THINK):]
                    self._in_think = False
                    continue
                keep = _partial_tag_len(self._buf, CLOSE_THINK)
                safe = len(self._buf) - keep
                if safe > 0:
                    self._emit("reasoning", self._buf[:safe])
                    self._buf = self._buf[safe:]
                break

    def flush(self) -> None:
        if self._buf:
            self._emit("reasoning" if self._in_think else "content", self._buf)
            self._buf = ""


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("任务已被用户取消。")


def load_template(name: str) -> str:
    path = settings.prompts_dir / f"{name}.txt"
    if not path.exists():
        raise FileNotFoundError(f"找不到提示词模板：{path}")
    return path.read_text(encoding="utf-8")


def _get_client():
    try:
        from openai import OpenAI
    except ModuleNotFoundError as exc:
        if exc.name != "openai":
            raise
        OpenAI = None

    if not settings.venice_api_key:
        raise ValueError("未配置 VENICE_API_KEY，请在 .env 文件中填写。")
    if OpenAI is None:
        return None
    return OpenAI(api_key=settings.venice_api_key, base_url=settings.venice_base_url)


def chat(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str | None = None,
    temperature: float = 0.8,
    max_tokens: int | None = None,
    frequency_penalty: float | None = None,
    presence_penalty: float | None = None,
    timeout: float = 60.0,
    stream: bool = False,
    on_token: Callable[[str, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    _check_cancel(cancel_event)
    client = _get_client()
    kwargs: dict[str, Any] = {
        "model": model or settings.venice_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "timeout": timeout,
    }
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if frequency_penalty is not None:
        kwargs["frequency_penalty"] = frequency_penalty
    if presence_penalty is not None:
        kwargs["presence_penalty"] = presence_penalty

    if stream:
        kwargs["stream"] = True
        content_parts: list[str] = []

        def emit(channel: str, chunk: str) -> None:
            if not chunk:
                return
            if channel == "content":
                content_parts.append(chunk)
            if on_token is not None:
                on_token(channel, chunk)

        splitter = _ThinkSplitter(emit)

        if client is None:
            import requests

            req_timeout = kwargs.pop("timeout")
            response = requests.post(
                settings.venice_base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {settings.venice_api_key}"},
                timeout=req_timeout,
                json=kwargs,
                allow_redirects=False,
                stream=True,
            )
            try:
                response.raise_for_status()
                for raw_line in response.iter_lines(decode_unicode=True):
                    _check_cancel(cancel_event)
                    if not raw_line:
                        continue
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        event = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    choices = event.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        emit("reasoning", reasoning)
                    content = delta.get("content")
                    if content:
                        splitter.feed(content)
                splitter.flush()
            finally:
                response.close()
        else:
            resp_stream = client.chat.completions.create(**kwargs)
            try:
                for event in resp_stream:
                    _check_cancel(cancel_event)
                    choices = getattr(event, "choices", None) or []
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    if delta is None:
                        continue
                    reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if reasoning:
                        emit("reasoning", reasoning)
                    content = getattr(delta, "content", None)
                    if content:
                        splitter.feed(content)
                splitter.flush()
            finally:
                close_fn = getattr(resp_stream, "close", None)
                if callable(close_fn):
                    close_fn()

        _check_cancel(cancel_event)
        return "".join(content_parts).strip()

    if client is None:
        import requests

        response = requests.post(
            settings.venice_base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {settings.venice_api_key}"},
            timeout=kwargs.pop("timeout"),
            json=kwargs,
            allow_redirects=False,
        )
        response.raise_for_status()
        msg = response.json()["choices"][0]["message"]
        text = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    else:
        resp = client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        text = msg.content or ""
        reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""

    _check_cancel(cancel_event)
    if on_token is not None:
        if reasoning:
            on_token("reasoning", reasoning)
        parts: list[str] = []

        def emit_sync(channel: str, chunk: str) -> None:
            if channel == "content":
                parts.append(chunk)
            on_token(channel, chunk)

        splitter = _ThinkSplitter(emit_sync)
        splitter.feed(text)
        splitter.flush()
        return "".join(parts).strip()

    return text.strip()


TEMPERATURES = {"plan": 0.8, "script": 0.8, "archive": 0.3, "board": 0.35, "compile": 0.3}

STAGE_DEFAULTS: dict[str, dict[str, Any]] = {
    "plan":    {"model": "obliteratus-kimi-k3-1-pro", "frequency_penalty": 0.3, "presence_penalty": 0.2, "max_tokens": 4000},
    "script":  {"model": "obliteratus-kimi-k3-1-pro", "frequency_penalty": 0.4, "presence_penalty": 0.25, "max_tokens": 8000},
    "archive": {"model": "deepseek-v4-1-flash-1214-unrestricted", "max_tokens": 1500},
    "board":   {"model": "deepseek-v4-1-flash-1214-unrestricted", "max_tokens": 16000},
    "compile": {"model": "deepseek-v4-1-flash-1214-unrestricted", "max_tokens": 4000},
}


def generate(project, stage, system, message, **kwargs):
    """Keep the project choice separate from the unmodified system template."""
    job_ctx = kwargs.pop("job_ctx", None)
    _, scale = studio.content_scale(project)
    if scale:
        message += f"\n\n【作品内容尺度（固定）】{scale}"
    temperature = project.get("temperatures", {}).get(stage, TEMPERATURES[stage])
    for k, v in STAGE_DEFAULTS.get(stage, {}).items():
        kwargs.setdefault(k, v)
    if job_ctx is not None:
        if job_ctx.on_prompt is not None:
            job_ctx.on_prompt(kwargs.get("model") or settings.venice_model, system, message)
        kwargs.setdefault("stream", True)
        if job_ctx.on_token is not None:
            kwargs.setdefault("on_token", job_ctx.on_token)
        kwargs.setdefault("cancel_event", job_ctx.cancel_event)
    return chat(system, message, temperature=temperature, **kwargs)


RULE_FIELDS = {
    "planner": "planner_rule",
    "scriptwriter": "scriptwriter_rule",
    "director": "director_rule",
    "tag_compiler": "compiler_rule",
}


def render_template(project, template, **values):
    """Substitute named tokens once. Preserve unknown tokens and literal JSON."""
    text = load_template(template)
    key = studio.tone_key(project)
    level = studio.tone_levels.get(key, {})
    field = RULE_FIELDS[template]
    rule = level.get(field, "").strip()
    values.update(
        {field: rule, "tone_rule": rule, "tone_level": key, "tone_name": level.get("name", "")}
    )
    used = set()

    def replace(match):
        token = match.group()
        if token in ("{{", "}}"):
            return token[0]
        name = token[1:-1]
        used.add(name)
        return str(values.get(name, token))

    result = re.sub(r"{{|}}|{\w+}", replace, text)
    if rule and not used.intersection((field, "tone_rule")):
        result += "\n\n" + rule
    return result


def get_balance() -> dict[str, Any]:
    import requests
    url = settings.venice_base_url.rstrip("/") + "/api_keys/rate_limits"
    resp = requests.get(
        url,
        headers={"Authorization": f"Bearer {settings.venice_api_key}"},
        timeout=15.0,
    )
    resp.raise_for_status()
    data = resp.json().get("data", {})
    return {
        "ok": data.get("accessPermitted", False),
        "balances": data.get("balances", {}),
        "next_reset": data.get("nextEpochBegins"),
    }