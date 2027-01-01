"""One in-memory render batch at a time. Never hold the status lock during GPU I/O."""
from copy import deepcopy
from threading import Event, Lock, Thread
from time import monotonic, time
from urllib.parse import quote
from uuid import uuid4

from . import jobs, renderer

_lock = Lock()
_cancel = Event()
_state = dict(
    running=False,
    task_id=None,
    job_id=None,
    current_panel=None,
    completed=0,
    total=0,
    results=[],
    errors=[],
    cancelled=False,
)


def status():
    with _lock:
        result = deepcopy(_state)
    started = result.pop("started", None)
    result["elapsed"] = round(monotonic() - started, 1) if started else 0
    return result


def cancel():
    job_id = None
    with _lock:
        if _state["running"]:
            _cancel.set()
            _state["cancelled"] = True
            job_id = _state.get("job_id")
    if job_id:
        jobs.cancel_job(job_id)


def submit(panels, params, assemble, job_id=None):
    if not panels:
        raise ValueError("没有待绘制的已编译分镜。")
    with _lock:
        if _state["running"]:
            raise ValueError("已有绘制任务。")
        _cancel.clear()
        if job_id is None:
            j = jobs.create_job(
                project_id=params.get("project_id") or "",
                chapter_key=params.get("chapter_key") or "",
                stage="render",
                model=params.get("style") or "gpu",
                status="running",
                items=[
                    {"id": int(pid), "title": "", "status": "pending", "output": "", "error": ""}
                    for pid in panels
                ],
            )
            job_id = j.job_id
        else:
            jobs.update_job(
                job_id,
                status="running",
                model=params.get("style") or "gpu",
                items=[
                    {"id": int(pid), "title": "", "status": "pending", "output": "", "error": ""}
                    for pid in panels
                ],
            )
        _state.update(
            task_id=uuid4().hex,
            job_id=job_id,
            chapter_key=params.get("chapter_key"),
            project_id=params.get("project_id"),
            running=True,
            current_panel=None,
            started=None,
            completed=0,
            total=len(panels),
            results=[],
            errors=[],
            cancelled=False,
        )
        try:
            Thread(
                target=_worker, args=(panels, params, assemble, job_id), daemon=True, name="studio-render"
            ).start()
        except Exception:
            _state["running"] = False
            jobs.update_job(job_id, status="error", error="无法启动绘制线程")
            raise
    return job_id


def _error(exc):
    return (
        f"{type(exc).__name__}：{str(exc)[:220]}"
        if isinstance(exc, (ValueError, RuntimeError))
        else f"{type(exc).__name__}，请检查 GPU 服务及文件"
    )


def _worker(panels, params, assemble, job_id):
    job_obj = jobs.get_job_obj(job_id)
    try:
        for pid in panels:
            with _lock:
                if _cancel.is_set() or (job_obj and job_obj.cancel_event.is_set()):
                    _cancel.set()
                    break
                start = monotonic()
                _state.update(current_panel=pid, started=start)
            jobs.update_item(job_id, int(pid), status="running", error="")
            error = None
            try:
                renderer.render(panel=pid, no_assemble=True, report=lambda _: None, **params)
            except Exception as exc:
                error = _error(exc)
            with _lock:
                if error:
                    _state["errors"].append(f"第 {pid} 格 · {error}")
                _state["results"].append(
                    dict(panel=pid, seconds=round(monotonic() - start, 2), error=error)
                )
                _state.update(current_panel=None, started=None, completed=len(_state["results"]))
            if error:
                jobs.update_item(job_id, int(pid), status="error", error=error)
            else:
                proj = quote(str(params.get("project_id") or ""))
                ch = quote(str(params.get("chapter_key") or ""))
                thumb_url = f"/image/panel/{pid}?project_id={proj}&chapter_key={ch}&thumb=1&t={int(time())}"
                jobs.update_item(job_id, int(pid), status="done", output=thumb_url, error="")
        if assemble and not _cancel.is_set() and not status()["errors"]:
            from . import session, storage

            if session.page_ready(storage.load_session()):
                renderer.layout(mode=params["mode"], chapter_key=params.get("chapter_key"),
                                project_id=params.get("project_id"))
        if _cancel.is_set() or (job_obj and job_obj.cancel_event.is_set()):
            jobs.cancel_job(job_id)
        else:
            errs = status()["errors"]
            if errs:
                jobs.update_job(job_id, status="error", error="\n".join(errs))
            else:
                jobs.update_job(job_id, status="done")
    except Exception as exc:
        err = _error(exc)
        with _lock:
            _state["errors"].append(err)
        jobs.update_job(job_id, status="error", error=err)
    finally:
        with _lock:
            _state.update(running=False, current_panel=None, started=None)
