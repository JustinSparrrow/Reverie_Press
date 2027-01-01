import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from comic_studio import jobs
from comic_studio.jobs import JobCancelledError
from comic_studio.llm import client as llm_client
from comic_studio.drawing import compiler
from comic_studio import web


@pytest.fixture(autouse=True)
def _clean_jobs():
    jobs.clear_all_for_tests()
    yield
    jobs.clear_all_for_tests()


def test_think_splitter_across_chunk_boundaries():
    emitted = []
    splitter = llm_client._ThinkSplitter(lambda ch, txt: emitted.append((ch, txt)))
    for chunk in ["你好", "<thi", "nk>先想", "一下</th", "ink>正文", "<think>tail"]:
        splitter.feed(chunk)
    splitter.flush()

    reasoning = "".join(t for c, t in emitted if c == "reasoning")
    content = "".join(t for c, t in emitted if c == "content")
    assert reasoning == "先想一下tail"
    assert content == "你好正文"


def test_jobs_lifecycle_sse_and_cancel_protection():
    job = jobs.create_job(project_id="p1", chapter_key="draft", stage="script", model="test-model")
    assert len(job.job_id) == 8

    # Start subscriber in background to capture snapshot + incremental events
    events = []
    sub_done = threading.Event()

    def _consume():
        for raw in jobs.subscribe(job.job_id, heartbeat_seconds=1.0):
            events.append(raw)
        sub_done.set()

    t = threading.Thread(target=_consume, daemon=True)
    t.start()
    time.sleep(0.05)

    jobs.update_job(job.job_id, status="running")
    jobs.append_token(job.job_id, channel="reasoning", text="thinking...")
    jobs.append_token(job.job_id, channel="content", text="hello ")
    jobs.cancel_job(job.job_id)
    # Cancelled job must not revert to done
    jobs.update_job(job.job_id, status="done")
    # Tokens after cancellation are ignored
    jobs.append_token(job.job_id, channel="content", text="IGNORED")

    assert sub_done.wait(timeout=2.0)
    joined = "".join(events)
    assert "event: snapshot" in joined
    assert "event: token" in joined
    assert "thinking..." in joined
    assert "hello " in joined
    assert "IGNORED" not in joined
    final = jobs.get_job(job.job_id)
    assert final["status"] == "cancelled"
    assert final["output_text"] == "hello "


def test_jobs_retention_keeps_latest_20_finished():
    ids = []
    for i in range(25):
        j = jobs.create_job(project_id="p1", stage="plan", status="running")
        jobs.update_job(j.job_id, status="done")
        ids.append(j.job_id)
    assert jobs.get_job(ids[0]) is None
    assert jobs.get_job(ids[4]) is None
    assert jobs.get_job(ids[5]) is not None
    assert jobs.get_job(ids[-1]) is not None


def test_chat_streaming_requests_fallback_splits_reasoning_and_content():
    lines = [
        'data: {"choices":[{"delta":{"reasoning_content":"R1-"}}]}',
        'data: {"choices":[{"delta":{"content":"<thi"}}]}',
        'data: {"choices":[{"delta":{"content":"nk>R2</think>Clean"}}]}',
        'data: {"choices":[{"delta":{"content":" Output"}}]}',
        "data: [DONE]",
    ]
    closed = {"flag": False}

    class FakeResp:
        def raise_for_status(self):
            pass

        def iter_lines(self, decode_unicode=True):
            for ln in lines:
                yield ln

        def close(self):
            closed["flag"] = True

    tokens = []
    with (
        patch.object(llm_client, "_get_client", return_value=None),
        patch("requests.post", return_value=FakeResp()),
    ):
        result = llm_client.chat(
            "sys",
            "usr",
            stream=True,
            on_token=lambda ch, txt: tokens.append((ch, txt)),
        )

    assert closed["flag"] is True
    assert result == "Clean Output"
    assert "".join(t for c, t in tokens if c == "reasoning") == "R1-R2"
    assert "".join(t for c, t in tokens if c == "content") == "Clean Output"


def test_chat_streaming_cancel_closes_connection_immediately():
    cancel = threading.Event()
    closed = {"flag": False}
    seen = []

    class FakeResp:
        def raise_for_status(self):
            pass

        def iter_lines(self, decode_unicode=True):
            yield 'data: {"choices":[{"delta":{"content":"first"}}]}'
            cancel.set()
            yield 'data: {"choices":[{"delta":{"content":"second"}}]}'

        def close(self):
            closed["flag"] = True

    with (
        patch.object(llm_client, "_get_client", return_value=None),
        patch("requests.post", return_value=FakeResp()),
    ):
        with pytest.raises(JobCancelledError):
            llm_client.chat(
                "sys",
                "usr",
                stream=True,
                on_token=lambda ch, txt: seen.append(txt),
                cancel_event=cancel,
            )

    assert closed["flag"] is True
    assert "".join(seen) == "first"


def test_compile_manga_page_reports_items_and_stops_on_cancel():
    job = jobs.create_job(project_id="p1", chapter_key="ch_1", stage="compile", status="running")
    ctx = jobs.make_context(job.job_id)
    sb = [
        {"id": 1, "title": "A", "characters": [], "shot_type": "upper body"},
        {"id": 2, "title": "B", "characters": [], "shot_type": "upper body"},
        {"id": 3, "title": "C", "characters": [], "shot_type": "upper body"},
    ]
    calls = []

    def fake_gen_tags(project, sc, chars_db, sw, sh, note="", timeout=35.0, job_ctx=None):
        calls.append(sc["id"])
        if sc["id"] == 2:
            ctx.cancel_event.set()
            raise JobCancelledError("cancelled")
        return f"tag_{sc['id']}"

    with (
        patch.object(compiler, "generate_tags", side_effect=fake_gen_tags),
        patch.object(compiler, "character_roster", return_value={}),
    ):
        with pytest.raises(JobCancelledError):
            compiler.compile_manga_page({"frame": "portrait"}, sb, job_ctx=ctx)

    assert calls == [1, 2]
    snap = jobs.get_job(job.job_id)
    statuses = {it["id"]: it["status"] for it in snap["items"]}
    assert statuses[1] == "done"
    assert statuses[2] == "cancelled"
    assert statuses[3] == "pending"


def test_web_async_run_current_stream_and_cancel():
    client = web.app.test_client()
    fake_state = {
        "project_id": "p1",
        "active_chapter_key": "draft",
        "current_outline": "",
        "current_storyboard": [],
        "draft_script": "OLD",
        "draft_archived": False,
    }

    def slow_script(**kwargs):
        ctx = kwargs["job_ctx"]
        ctx.on_token("reasoning", "plan")
        ctx.on_token("content", "part1 ")
        time.sleep(0.05)
        ctx.check_cancelled()
        return "part1 part2"

    with (
        patch.object(web.projects, "active_id", return_value="p1"),
        patch.object(web.storage, "load_session", return_value=fake_state),
        patch.object(web.render_queue, "status", return_value={"running": False}),
        patch.object(web.workflow, "script", side_effect=slow_script),
    ):
        resp = client.post(
            "/api/run/script",
            data={"token": web.token, "project_id": "p1", "direction": "test", "length": "500"},
            headers={"Host": "localhost"},
        )
        assert resp.status_code == 202
        body = resp.get_json()
        assert body["stage"] == "script"
        job_id = body["job_id"]

        cur = client.get("/api/jobs/current?project_id=p1&chapter_key=draft", headers={"Host": "localhost"})
        assert cur.status_code == 200
        assert cur.get_json()["stages"]["script"]["job_id"] == job_id

        stream = client.get(f"/api/jobs/{job_id}/stream", headers={"Host": "localhost"})
        assert stream.status_code == 200
        assert "text/event-stream" in stream.content_type
        assert stream.headers.get("X-Accel-Buffering") == "no"
        raw = b"".join(stream.response).decode("utf-8")
        assert "event: snapshot" in raw
        assert "part1 " in raw
        assert '"status": "done"' in raw

        # Cancel unknown job returns 404
        c404 = client.post(
            "/api/jobs/nope1234/cancel",
            headers={"Host": "localhost", "X-CSRF-Token": web.token},
        )
        assert c404.status_code == 404
