"""HTTP client for the remote Colab FastAPI GPU rendering server."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import requests

from ..config import settings


def _encode_image_b64(path: str | Path) -> str:
    data = Path(path).read_bytes()
    return base64.b64encode(data).decode("ascii")


def _headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if settings.gpu_server_api_key:
        headers["X-API-Key"] = settings.gpu_server_api_key
    return headers


def _ensure_url() -> str:
    if not settings.gpu_server_url:
        raise ValueError(
            "未配置 GPU_SERVER_URL。请先运行 Colab 上的 colab_gpu_server.ipynb，"
            "然后把隧道地址填入本地 .env 的 GPU_SERVER_URL。"
        )
    return settings.gpu_server_url


def check_health(timeout: float = 15.0) -> dict[str, Any]:
    url = f"{_ensure_url()}/health"
    resp = requests.get(url, headers=_headers(), timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def txt2img(
    prompt: str,
    negative_prompt: str = "",
    *,
    width: int = 1024,
    height: int = 1024,
    steps: int = 28,
    cfg: float = 5.5,
    seed: int = -1,
    ip_ref_path: str | Path | None = None,
    ip_scale: float = 0.0,
    timeout: float = 180.0,
) -> tuple[bytes, int, int]:
    """Call /txt2img and return (png_bytes, used_seed, prompt_chunks)."""
    payload: dict[str, Any] = {
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "width": int(width),
        "height": int(height),
        "steps": int(steps),
        "cfg": float(cfg),
        "seed": int(seed),
        "ip_scale": float(ip_scale),
    }
    return _generate("txt2img", payload, ip_ref_path, timeout)


def img2img(
    init_image_path: str | Path,
    prompt: str,
    negative_prompt: str = "",
    *,
    strength: float = 0.55,
    steps: int = 28,
    cfg: float = 5.5,
    seed: int = -1,
    ip_ref_path: str | Path | None = None,
    ip_scale: float = 0.0,
    timeout: float = 180.0,
) -> tuple[bytes, int, int]:
    """Call /img2img and return (png_bytes, used_seed, prompt_chunks)."""
    payload: dict[str, Any] = {
        "init_image_b64": _encode_image_b64(init_image_path),
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "strength": float(strength),
        "steps": int(steps),
        "cfg": float(cfg),
        "seed": int(seed),
        "ip_scale": float(ip_scale),
    }
    return _generate("img2img", payload, ip_ref_path, timeout)


def _generate(endpoint, payload, ip_ref_path, timeout):
    if ip_ref_path and payload["ip_scale"] > 0 and Path(ip_ref_path).exists():
        payload["ip_image_b64"] = _encode_image_b64(ip_ref_path)

    resp = requests.post(
        f"{_ensure_url()}/{endpoint}",
        json=payload,
        headers=_headers(),
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"GPU 服务端报错 ({resp.status_code}): {resp.text[:400]}")

    data = resp.json()
    png_bytes = base64.b64decode(data["image_b64"])
    return png_bytes, int(data["seed"]), int(data.get("prompt_chunks", 1))
