"""Thread-safe in-memory job center with SSE pub/sub for comic_studio."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import queue
import threading
import time
from typing import Any, Callable, Iterator
from uuid import uuid4

MAX_HISTORY = 20
STAGES = ("plan", "script", "board", "compile", "render")
TERMINAL_STATUSES = ("done", "error", "cancelled")


class JobCancelledError(Exception):
    """Raised when a running job is cancelled via its cancel_event."""


@dataclass
class JobContext:
    """Context passed down into workflow / LLM / compiler functions."""

    job_id: str
    cancel_event: threading.Event
    on_token: Callable[[str, str], None] | None = None
    on_item: Callable[..., None] | None = None
    on_prompt: Callable[[str, str, str], None] | None = None
    on_items_init: Callable[[list[dict[str, Any]]], None] | None = None

    def check_cancelled(self) -> None:
        if self.cancel_event and self.cancel_event.is_set():
            raise JobCancelledError("任务已被用户取消。")


@dataclass
class Job:
    job_id: str
    project_id: str = ""
    chapter_key: str = ""
    stage: str = ""
    status: str = "queued"
    model: str = ""
    started_at: float | None = None
    finished_at: float | None = None
    prompt_system: str = ""
    prompt_user: str = ""
    reasoning_text: str = ""
    output_text: str = ""
    error: str = ""
    items: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "project_id": self.project_id,
            "chapter_key": self.chapter_key,
            "stage": self.stage,
            "status": self.status,
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "prompt_system": self.prompt_system,
            "prompt_user": self.prompt_user,
            "reasoning_text": self.reasoning_text,
            "output_text": self.output_text,
            "error": self.error,
            "items": deepcopy(self.items),
            "meta": deepcopy(self.meta),
        }


_lock = threading.RLock()
_jobs: dict[str, Job] = {}
_order: list[str] = []  # creation order
_subscribers: dict[str, list[queue.Queue]] = {}


def _prune_locked() -> None:
    """Keep all non-terminal jobs plus the latest MAX_HISTORY terminal jobs."""
    finished_ids = [jid for jid in _order if jid in _jobs and _jobs[jid].status in TERMINAL_STATUSES]
    excess = len(finished_ids) - MAX_HISTORY
    if excess <= 0:
        return
    for jid in finished_ids[:excess]:
        _jobs.pop(jid, None)
        _subscribers.pop(jid, None)
        if jid in _order:
            _order.remove(jid)


def _broadcast_locked(job_id: str, event: str, data: dict[str, Any]) -> None:
    subs = _subscribers.get(job_id)
    if not subs:
        return
    payload = (event, data)
    dead: list[queue.Queue] = []
    for q in subs:
        try:
            q.put_nowait(payload)
        except queue.Full:
            dead.append(q)
    for q in dead:
        try:
            subs.remove(q)
        except ValueError:
            pass


def _format_sse(event: str, data: dict[str, Any]) -> str:
    body = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {body}\n\n"


def create_job(
    *,
    project_id: str = "",
    chapter_key: str = "",
    stage: str = "",
    model: str = "",
    prompt_system: str = "",
    prompt_user: str = "",
    items: list[dict[str, Any]] | None = None,
    status: str = "queued",
    meta: dict[str, Any] | None = None,
) -> Job:
    job_id = uuid4().hex[:8]
    now = time.time()
    job = Job(
        job_id=job_id,
        project_id=project_id or "",
        chapter_key=chapter_key or "",
        stage=stage or "",
        status=status,
        model=model or "",
        started_at=now if status == "running" else None,
        finished_at=None,
        prompt_system=prompt_system or "",
        prompt_user=prompt_user or "",
        reasoning_text="",
        output_text="",
        error="",
        items=deepcopy(items) if items else [],
        meta=deepcopy(meta) if meta else {},
    )
    with _lock:
        _jobs[job_id] = job
        _order.append(job_id)
        _prune_locked()
    return job


def get_job(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        return job.to_dict() if job else None


def get_job_obj(job_id: str) -> Job | None:
    with _lock:
        return _jobs.get(job_id)


def make_context(job_id: str) -> JobContext:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise KeyError(f"Unknown job_id: {job_id}")
        cancel_event = job.cancel_event

    def _on_token(channel: str, text: str) -> None:
        append_token(job_id, channel=channel, text=text)

    def _on_item(item_id: int, **fields: Any) -> None:
        update_item(job_id, item_id, **fields)

    def _on_prompt(model: str, prompt_system: str, prompt_user: str) -> None:
        fields: dict[str, Any] = {}
        if model:
            fields["model"] = model
        if prompt_system is not None:
            fields["prompt_system"] = prompt_system
        if prompt_user is not None:
            fields["prompt_user"] = prompt_user
        if fields:
            update_job(job_id, **fields)

    def _on_items_init(items: list[dict[str, Any]]) -> None:
        set_items(job_id, items)

    return JobContext(
        job_id=job_id,
        cancel_event=cancel_event,
        on_token=_on_token,
        on_item=_on_item,
        on_prompt=_on_prompt,
        on_items_init=_on_items_init,
    )


def update_job(job_id: str, **fields: Any) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        new_status = fields.get("status")
        if new_status == "done" and job.cancel_event.is_set():
            fields.pop("status", None)
            new_status = None
        if new_status == "running" and job.started_at is None:
            job.started_at = time.time()
        if new_status in TERMINAL_STATUSES and job.finished_at is None:
            job.finished_at = time.time()
        for key, value in fields.items():
            if key == "items":
                job.items = deepcopy(value)
            elif key == "meta" and isinstance(value, dict):
                job.meta.update(value)
            elif hasattr(job, key) and key not in ("job_id", "cancel_event"):
                setattr(job, key, value)
        snapshot = job.to_dict()
        _broadcast_locked(
            job_id,
            "status",
            {
                "job_id": job_id,
                "stage": job.stage,
                "status": job.status,
                "model": job.model,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "prompt_system": job.prompt_system,
                "prompt_user": job.prompt_user,
                "error": job.error,
                "items": deepcopy(job.items),
                "meta": deepcopy(job.meta),
            },
        )
        if job.status in TERMINAL_STATUSES:
            _prune_locked()
        return snapshot


def append_token(job_id: str, channel: str = "content", text: str = "") -> None:
    if not text:
        return
    with _lock:
        job = _jobs.get(job_id)
        if not job or job.cancel_event.is_set():
            return
        if channel == "reasoning":
            job.reasoning_text += text
        else:
            job.output_text += text
        _broadcast_locked(
            job_id,
            "token",
            {
                "job_id": job_id,
                "channel": "reasoning" if channel == "reasoning" else "content",
                "text": text,
            },
        )


def set_items(job_id: str, items: list[dict[str, Any]]) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job.items = deepcopy(items)
        _broadcast_locked(
            job_id,
            "status",
            {
                "job_id": job_id,
                "stage": job.stage,
                "status": job.status,
                "items": deepcopy(job.items),
            },
        )


def update_item(job_id: str, item_id: int, **fields: Any) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        target = next((it for it in job.items if int(it["id"]) == int(item_id)), None)
        if target is None:
            target = {"id": int(item_id), "status": "pending", "output": "", "error": ""}
            job.items.append(target)
        for key, value in fields.items():
            if key in ("status", "output", "error", "title"):
                target[key] = value
        item_copy = deepcopy(target)
        _broadcast_locked(
            job_id,
            "item_update",
            {"job_id": job_id, "item": item_copy},
        )
        return item_copy


def cancel_job(job_id: str) -> bool:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return False
        job.cancel_event.set()
        if job.status in ("queued", "running"):
            job.status = "cancelled"
            if job.finished_at is None:
                job.finished_at = time.time()
            for item in job.items:
                if item.get("status") in ("pending", "running"):
                    item["status"] = "cancelled"
            _broadcast_locked(
                job_id,
                "status",
                {
                    "job_id": job_id,
                    "stage": job.stage,
                    "status": job.status,
                    "model": job.model,
                    "started_at": job.started_at,
                    "finished_at": job.finished_at,
                    "error": job.error,
                    "items": deepcopy(job.items),
                },
            )
            _prune_locked()
        return True


def has_active_job(project_id: str | None = None) -> bool:
    with _lock:
        for job in _jobs.values():
            if job.status in ("queued", "running"):
                if not project_id or job.project_id == project_id:
                    return True
        return False


def list_current(project_id: str | None = None, chapter_key: str | None = None) -> dict[str, dict[str, Any]]:
    """Return latest job snapshot per stage for restoring the top pipeline bar."""
    result: dict[str, dict[str, Any]] = {}
    with _lock:
        for jid in reversed(_order):
            job = _jobs.get(jid)
            if not job or job.stage not in STAGES:
                continue
            if job.stage in result:
                continue
            if project_id and job.project_id != project_id:
                continue
            if chapter_key and job.stage in ("board", "compile", "render"):
                if job.chapter_key and job.chapter_key != chapter_key:
                    continue
            result[job.stage] = job.to_dict()
            if len(result) == len(STAGES):
                break
    return result


def subscribe(job_id: str, heartbeat_seconds: float = 15.0) -> Iterator[str]:
    """Yield SSE events for a job: initial snapshot, incremental updates, heartbeats."""
    sub_queue: queue.Queue = queue.Queue(maxsize=2048)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            yield _format_sse("error", {"error": "任务不存在或已过期。", "job_id": job_id})
            return
        snapshot = job.to_dict()
        already_done = job.status in TERMINAL_STATUSES
        if not already_done:
            _subscribers.setdefault(job_id, []).append(sub_queue)

    yield _format_sse("snapshot", snapshot)
    if already_done:
        return

    try:
        while True:
            try:
                event, data = sub_queue.get(timeout=heartbeat_seconds)
            except queue.Empty:
                with _lock:
                    cur = _jobs.get(job_id)
                    if not cur or cur.status in TERMINAL_STATUSES:
                        yield _format_sse("status", cur.to_dict() if cur else {"job_id": job_id, "status": "error"})
                        break
                yield ": ping\n\n"
                continue
            yield _format_sse(event, data)
            if event == "status" and data.get("status") in TERMINAL_STATUSES:
                # Drain any remaining queued tokens/item updates before closing
                while True:
                    try:
                        ev2, d2 = sub_queue.get_nowait()
                        yield _format_sse(ev2, d2)
                    except queue.Empty:
                        break
                break
    finally:
        with _lock:
            subs = _subscribers.get(job_id)
            if subs and sub_queue in subs:
                subs.remove(sub_queue)
                if not subs:
                    _subscribers.pop(job_id, None)


def clear_all_for_tests() -> None:
    """Reset in-memory state (for unit tests only)."""
    with _lock:
        _jobs.clear()
        _order.clear()
        _subscribers.clear()
