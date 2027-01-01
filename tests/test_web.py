from contextlib import ExitStack
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from comic_studio.llm import client
from comic_studio import cli, config, characters, renderer, storage, web


class WebTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        settings = replace(
            config.settings,
            data_dir=root,
            refs_dir=root / "refs",
            output_dir=root / "output",
            session_state_path=root / "session.json",
            story_save_path=root / "story.json",
        )
        for module in (characters, config, renderer, web):
            stack.enter_context(patch.object(module, "settings", settings))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        stack.enter_context(
            patch.object(
                config.studio, "roster", {"Pilot": {"ref_image": "pilot.webp", "tags": "glasses"}}
            )
        )
        self.client = web.app.test_client()

    def run_op(self, op, **kwargs):
        resp = self.client.post(
            "/run/" + op, data=dict(token=web.token, **kwargs), follow_redirects=True
        )
        if op in ("render", "tune") and kwargs.get("tune_action") != "save":
            import time

            self.assertIn("已加入绘制队列", resp.get_data(as_text=True))
            end = time.monotonic() + 5
            while (status := self.client.get("/api/render/status").get_json())["running"]:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.01)
            self.assertFalse(status["errors"], status)
        else:
            self.assertIn("操作完成", resp.get_data(as_text=True))
        resp.close()

    def test_local(self):
        self.assertEqual(self.client.post("/run/init").status_code, 403)
        self.assertEqual(self.client.get("/", headers={"Host": "example.com"}).status_code, 403)

    def test_cast_profile_reaches_page_and_writing_memory(self):
        preset = config.studio.roster["Pilot"]
        preset.update(persona="沉着冷静", relation="领航员的同事")
        project = storage.init_story("航行")
        project["characters"]["Pilot"] = {"tags": "hat", "persona": " "}
        storage.save_story(project)
        page = self.client.get("/?tab=cast").get_data(as_text=True)
        self.assertIn("<h3>性格</h3>沉着冷静", page)
        self.assertIn("<h3>关系</h3>领航员的同事", page)
        with patch.object(client, "chat", side_effect=["大纲", "正文"]) as chat:
            self.run_op("plan", idea="启航", tone="", cast="Pilot")
            self.run_op("script", direction="", title="启航", length="100字")
        for call in chat.call_args_list:
            self.assertIn("沉着冷静", call.args[0])
            self.assertIn("领航员的同事", call.args[0])
        self.assertEqual(storage.load_story()["characters"], project["characters"])
        preset["persona"] = "细致谨慎"
        project["characters"]["Pilot"]["relation"] = "老朋友"
        card = characters.character_roster(project)["Pilot"]
        self.assertEqual(card["persona"], "细致谨慎")
        self.assertEqual(card["relation"], "老朋友")

    def test_board_error_logged_without_story_or_raw_response(self):
        self.prepare_render()
        before = storage.load_session()
        with patch.object(client, "chat", return_value='[{"title":"private-response"}') as chat:
            with self.assertLogs(web.app.logger, level="ERROR") as captured:
                response = self.client.post("/run/board", data=dict(
                    token=web.token, tab="board", count=1, style="", focus="private-focus"
                ), follow_redirects=True)
        page = response.get_data(as_text=True)
        self.assertIn("分镜导演返回的数据无法使用", page)
        self.assertIn("已保留原分镜", page)
        event = page.split("日志编号 ")[1][:8]
        log = captured.output[0]
        self.assertIn(event, log)
        self.assertIn("/run/board", log)
        self.assertIn("JSONDecodeError", log)
        self.assertNotIn("private-response", log)
        self.assertNotIn("private-focus", log)
        self.assertEqual(storage.load_session(), before)
        chat.assert_called_once()

    def test_round_trip(self):
        buf = BytesIO()
        Image.new("RGB", (60, 80)).save(buf, "WEBP")
        buf.seek(0)
        self.run_op("upload", name="Pilot", picture=(buf, "x.webp"))
        self.run_op("init", title="测试", world="星空", style="简洁")
        with patch.object(
            client,
            "chat",
            side_effect=[
                "大纲",
                "正文",
                "摘要",
                '[{"characters":["Pilot"],"title":"星图"}]',
                "glasses, sky",
            ],
        ):
            self.run_op("plan", idea="星图", tone="", cast="Pilot")
            self.run_op("script", direction="", title="星图", length="100字")
            self.run_op("archive")
            self.run_op("board", chapter=1, count=1, style="", focus="")
            self.run_op("compile", panel=0, note="")
        buf = BytesIO()
        Image.new("RGB", (60, 80)).save(buf, "PNG")
        with patch.object(
            renderer.gpu_client, "txt2img", return_value=(buf.getvalue(), 13, 1)
        ) as gpu:
            self.run_op(
                "render",
                panel=0,
                style=config.studio.active,
                steps=12,
                cfg=5,
                seed=0,
                ip_mult=1,
                mode="none",
            )
            self.assertTrue(Path(gpu.call_args.kwargs["ip_ref_path"]).is_file())
            cli.main(["render", "--panel", "1", "--no-assemble"])
            self.run_op("layout", mode="none")
        for tab in web.tabs:
            with self.client.get("/?tab=" + tab) as response:
                self.assertEqual(response.status_code, 200)
        for path in ("/image/cast/Pilot", "/image/page/latest", "/image/panel/1"):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200)

    def test_http_fallback(self):
        with patch.object(client, "_get_client", return_value=None), patch("requests.post") as post:
            post.return_value.json.return_value = {"choices": [{"message": {"content": "mock"}}]}
            self.assertEqual(client.chat("system", "user"), "mock")
            self.assertNotIn("timeout", post.call_args.kwargs["json"])

    def test_fixed_scale_and_edits(self):
        self.run_op(
            "init", title="Test", world="", style="", content_scale="custom", custom_scale="固定值"
        )
        self.run_op(
            "options",
            frame="tall",
            steps=20,
            cfg=5,
            seed=-1,
            ip_mult=1,
            plan=0.65,
            script=0.6,
            archive=0.2,
            board=0.3,
            compile=0.4,
        )
        self.client.post(
            "/run/init",
            data=dict(token=web.token, title="Test", world="", style="", content_scale="other"),
        )
        self.assertEqual(storage.load_story()["content_scale"], "固定值")
        with patch.object(
            client, "chat", side_effect=["draft", "script", "summary", '[{"title":"A"}]', "sky"]
        ) as chat:
            self.run_op("plan", idea="sky", tone="")
            self.run_op("edit_outline", text="revised outline")
            self.run_op("script", direction="", length="100", title="demo")
            self.run_op("edit_script", text="revised draft", title="new")
            self.run_op("archive")
            self.run_op("edit_summary", chapter=1, text="new summary")
            self.run_op("board", chapter=1, count=1, style="", focus="")
            self.run_op(
                "edit_scene",
                panel=1,
                title="B",
                characters="",
                shot_type="upper body",
                bubble="Hi",
                outfit="on",
            )
            self.run_op("compile", panel=0, note="")
            self.run_op("edit_tags", panel=1, tags="mountain")
            calls = chat.call_args_list
            self.assertEqual([c.kwargs["temperature"] for c in calls], [0.65, 0.6, 0.2, 0.3, 0.4])
            self.assertTrue(all("固定值" in c.args[1] for c in calls))
            self.assertIn("revised outline", calls[1].args[1])
            self.assertIn("revised draft", calls[3].args[1])
            self.assertIn('"title": "B"', calls[4].args[1])
        job = storage.load_session()["current_manga_page"][0]
        self.assertEqual((job["height"], job["core_tags"]), (1344, "mountain"))
        self.assertEqual(storage.load_story()["chapters"][0]["summary"], "new summary")
        image = BytesIO()
        Image.new("RGB", (120, 160), "blue").save(image, "PNG")
        image.seek(0)
        self.run_op("replace_image", panel=1, picture=(image, "custom.png"))
        self.run_op("bubble", panel=1, corner="top-left", shape="normal", bubble="Hello")
        self.run_op("layout", width=600, gap=20, mode="none")
        with Image.open(storage.load_session()["page_path"]) as strip:
            self.assertEqual(strip.size, (600, 800))
        self.assertIn('min="-1"', self.client.get("/?tab=options").get_data(as_text=True))

    def test_external_character_manual_prompt_and_offline_layout(self):
        self.run_op("init", title="Test", world="", style="")
        self.run_op("edit_script", text="day", title="Day")
        with patch.object(
            client,
            "chat",
            side_effect=['[{"characters":["银狼"]}]', "silver wolf (honkai: star rail)"],
        ) as chat:
            self.run_op("board", chapter=0, count=1, style="", focus="")
            self.run_op(
                "edit_scene",
                panel=1,
                characters="银狼",
                shot_type="upper body",
                outfit="on",
                bubble="",
                extra_tags="rain",
                extra_presets="电影光影",
            )
            self.run_op("compile", panel=0, note="")
            self.assertIn("已知公开作品角色", chat.call_args.args[1])
            self.assertIn("silver wolf (honkai: star rail)", chat.call_args.args[1])
        job = storage.load_session()["current_manga_page"][0]
        self.assertIn("rain", job["final_prompt"])
        self.assertIn("cinematic lighting", job["final_prompt"])
        self.assertEqual(job["recommended_ip_scale"], 0.0)
        self.run_op("edit_prompt", panel=1, final_prompt="exact, manual")
        buf = BytesIO()
        Image.new("RGB", (160, 240), "red").save(buf, "PNG")
        with patch.object(
            renderer.gpu_client, "txt2img", return_value=(buf.getvalue(), 1, 1)
        ) as gpu:
            self.run_op(
                "render",
                panel=1,
                steps=10,
                cfg=4,
                seed=0,
                ip_mult=3,
                mode="none",
                style=config.studio.active,
                skip="on",
            )
            args = gpu.call_args.kwargs
            self.assertEqual(args["prompt"], "exact, manual")
            self.assertEqual(args["ip_scale"], 0)
            self.assertIsNone(args["ip_ref_path"])
            for kind, width in [("webtoon", 1080), ("b5", config.studio.layout["page_w"])]:
                self.run_op("layout", layout=kind, mode="none", border="on")
                with Image.open(storage.load_session()["page_path"]) as im:
                    self.assertEqual(im.width, width)
            gpu.assert_called_once()

    def test_mixed_cast_disables_reference(self):
        from comic_studio.drawing.compiler import compile_manga_page

        with patch.dict(config.studio.weights, multi=0.5), patch.object(
            client, "chat", return_value="blue"
        ) as chat:
            job = compile_manga_page({}, [dict(id=1, characters=["Pilot", "银狼"])])[0]
            self.assertIn("glasses", chat.call_args.args[1])
            self.assertIsNone(job["recommended_ref_path"])
            self.assertEqual(job["recommended_ip_scale"], 0)

    def test_preset_name_is_separate_from_model_description(self):
        preset = {"name": "显示名称", "description": "描述内容 {原样保留}"}
        with patch.dict(config.studio.content_scales, {"轻度": preset}, clear=True):
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn('value="轻度">显示名称</option>', page)
            self.assertNotIn("描述内容", page)
            self.run_op("init", title="Test", world="", style="", content_scale="轻度")
            story = storage.load_story()
            self.assertEqual(story["content_scale"], "轻度")
            preset["name"] = "更新名称"
            for tab in web.tabs:
                page = self.client.get("/?tab=" + tab).get_data(as_text=True)
                self.assertIn("更新名称", page)
                self.assertNotIn("描述内容", page)
            with patch.object(client, "chat") as chat:
                for stage in client.TEMPERATURES:
                    client.generate(story, stage, "system", "input")
                    system, message = chat.call_args.args
                    self.assertEqual(system, "system")
                    self.assertIn(preset["description"], message)
                    self.assertNotIn("更新名称", message)
                    self.assertNotIn("轻度", message)
            self.assertEqual(
                config.studio.content_scale({"content_scale": "旧自定义"}), ("自定义尺度", "旧自定义")
            )

    def prepare_render(self):
        self.run_op("init", title="Demo", world="", style="")
        self.run_op("edit_script", text="draft", title="Title")
        with patch.object(
            client, "chat", side_effect=['[{"title":"A"},{"title":"B"}]', "sky", "road"]
        ):
            self.run_op("board", chapter=0, count=2, style="", focus="")
            self.run_op("compile", panel=0, note="")

    def test_inflight_cancel_and_retry(self):
        from threading import Event
        import time

        self.prepare_render()
        entered, release = Event(), Event()

        def hold(**kwargs):
            entered.set()
            release.wait(4)
            return b"png", 1, 1

        with patch.object(renderer.gpu_client, "txt2img", side_effect=hold) as gpu:
            resp = self.client.post("/run/render", data=dict(token=web.token, all_panels=1, skip=1))
            try:
                self.assertEqual(resp.status_code, 303)
                self.assertTrue(entered.wait(2))
                status = self.client.get("/api/render/status").get_json()
                project_id = status["project_id"]
                self.assertEqual(project_id, storage.load_session()["project_id"])
                headers = {"X-CSRF-Token": web.token}
                for url in ("/api/projects", "/api/projects/switch"):
                    response = self.client.post(url, headers=headers, json=dict(
                        title="blocked", project_id=project_id))
                    self.assertEqual(response.status_code, 409)
                self.assertEqual(self.client.delete(
                    "/api/projects/" + project_id, headers=headers
                ).status_code, 409)
                self.assertTrue(status["running"])
                self.assertEqual(
                    self.client.post(
                        "/api/comic/switch", data=dict(token=web.token, chapter_key="draft")
                    ).status_code,
                    409,
                )
                self.assertEqual((status["current_panel"], status["total"]), (1, 2))
                self.assertEqual(
                    self.client.post(
                        "/run/reorder", data=dict(token=web.token, panel=1, action="down")
                    ).status_code,
                    409,
                )
                self.assertEqual(self.client.post("/api/render/cancel").status_code, 403)
                self.client.post("/api/render/cancel", data=dict(token=web.token))
            finally:
                release.set()
                end = time.monotonic() + 5
                while (status := self.client.get("/api/render/status").get_json())["running"]:
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.01)
            self.assertEqual(status["completed"], 1)
            self.assertTrue(status["cancelled"])
            self.run_op("render", redo_panels=1, skip=1)
            self.assertEqual(gpu.call_count, 2)
            self.assertEqual(gpu.call_args.kwargs["prompt"].count("road"), 1)
            cache = storage.load_session()["panel_cache"]
            self.run_op(
                "version", panel=1, version_id=cache["1"]["active_version_id"], status="redo"
            )
            self.run_op("render", redo_panels=1, skip=1)
            self.assertEqual(gpu.call_count, 3)
            cache = storage.load_session()["panel_cache"]
            self.assertEqual(len(cache["1"]["versions"]), 2)
            self.assertEqual(len(cache["2"]["versions"]), 1)

    def test_tune_uses_preview_exact_seed_and_active_layout(self):
        self.prepare_render()

        def png(color):
            buf = BytesIO()
            Image.new("RGB", (60, 80), color).save(buf, "PNG")
            return buf.getvalue()

        with patch.object(renderer.gpu_client, "txt2img", return_value=(png("red"), 42, 1)):
            self.run_op("render", all_panels=1, skip=1)
        with patch.object(renderer.gpu_client, "txt2img", return_value=(png("blue"), 43, 1)):
            self.run_op("render", panel=1, skip=1)
        first, second = storage.load_session()["panel_cache"]["1"]["versions"]
        params = dict(
            panel=1,
            version_id=second["version_id"],
            final_prompt="new",
            negative_prompt="bad",
            steps=12,
            cfg=3,
            seed=43,
            ip_scale=0.3,
            strength=0.45,
            img2img="on",
        )
        with patch.object(
            renderer.gpu_client, "img2img", return_value=(png("green"), 43, 1)
        ) as gpu:
            self.run_op("tune", **params)
            req = gpu.call_args.kwargs
            self.assertEqual(req["init_image_path"], Path(second["raw_path"]))
            self.assertEqual(
                (req["strength"], req["steps"], req["cfg"], req["seed"]), (0.45, 12, 3, 43)
            )
            self.assertEqual((req["prompt"], req["negative_prompt"]), ("new", "bad"))
        self.assertEqual(Path(first["raw_path"]).read_bytes(), png("red"))
        self.assertEqual(Path(second["raw_path"]).read_bytes(), png("blue"))
        self.assertEqual(len(storage.load_session()["panel_cache"]["1"]["versions"]), 3)
        for kind in ("webtoon", "b5"):
            self.run_op("layout", mode="none", layout=kind)
            with Image.open(storage.load_session()["page_path"]) as result:
                self.assertEqual(result.getpixel((140, 140)), (255, 0, 0))
        self.run_op("version", panel=1, version_id=second["version_id"], status="keep")
        self.assertNotIn("page_path", storage.load_session())
        self.run_op("layout", mode="none", layout="webtoon")
        with Image.open(storage.load_session()["page_path"]) as result:
            self.assertEqual(result.getpixel((140, 140)), (0, 0, 255))

    def test_tone_template_compatibility(self):
        self.run_op("init", title="Test", world="", style="")
        self.run_op("tone", tone_level="L2")
        project = storage.load_story()
        for template, field in client.RULE_FIELDS.items():
            rule = config.studio.tone_levels["L2"][field]
            with patch.object(
                client, "load_template", return_value="custom {" + field + "} {unknown} {{json}}"
            ):
                result = client.render_template(project, template, extra="not used")
                self.assertEqual(result, "custom " + rule + " {unknown} {json}")
            with patch.object(client, "load_template", return_value="custom"):
                self.assertEqual(client.render_template(project, template), "custom\n\n" + rule)

    def test_batch_continues_after_error(self):
        import time

        self.prepare_render()
        with patch.object(
            renderer.gpu_client, "txt2img", side_effect=[RuntimeError("offline"), (b"ok", 12, 1)]
        ):
            self.client.post("/run/render", data=dict(token=web.token, all_panels=1, skip=1))
            end = time.monotonic() + 5
            while (status := self.client.get("/api/render/status").get_json())["running"]:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.01)
        self.assertEqual(status["completed"], 2)
        self.assertIn("offline", status["errors"][0])
        self.assertEqual(list(storage.load_session()["panel_cache"]), ["2"])

    def test_legacy_load_and_select(self):
        import json

        self.prepare_render()
        state = storage.load_session()
        path = config.settings.output_dir / "old.png"
        Image.new("RGB", (60, 80), "blue").save(path)
        state["panel_cache"] = {"1": dict(raw_path=str(path), seed=19), "2": str(path)}
        state.pop("active_chapter_key", None)
        folder = storage.project_dir() / "comic_chapters"
        (folder / "draft.json").unlink()
        storage.session_path().write_text(json.dumps(state), encoding="utf8")
        for tab in web.tabs:
            resp = self.client.get("/?tab=" + tab)
            self.assertEqual(resp.status_code, 200)
        entry = storage.load_session()["panel_cache"]["1"]
        self.assertEqual(entry["active_version_id"], entry["versions"][0]["version_id"])
        self.assertEqual(entry["versions"][0]["status"], "keep")
        self.run_op("layout", mode="none", layout="webtoon")
        saved = json.loads(storage.session_path().read_text(encoding="utf8"))
        self.assertNotIn("panel_cache", saved)
        doc = json.loads((folder / "draft.json").read_text(encoding="utf8"))
        self.assertEqual(doc["panel_cache"]["1"]["versions"][0]["seed"], 19)
        self.assertTrue(path.exists())

    def test_focus_presets_optional_and_final_text(self):
        import yaml

        self.run_op("init", title="Demo", world="", style="")
        self.run_op("edit_script", text="draft", title="Title")
        source = config.PROJECT_ROOT / "config" / "studio.yaml"
        data = yaml.safe_load(source.read_text(encoding="utf8"))
        data.pop("focus_presets", None)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "studio.yaml"
            path.write_text(yaml.safe_dump(data), encoding="utf8")
            legacy = config.StudioConfig(path.parent)
            self.assertEqual(legacy.focus_presets, {})
            with patch.object(web, "studio", legacy):
                page = self.client.get("/?tab=board").get_data(as_text=True)
                self.assertIn("自定义 / 不使用预设", page)
                self.assertIn('name="focus"', page)
        with patch.dict(config.studio.focus_presets, {"广角": "远景开场"}, clear=True):
            page = self.client.get("/?tab=board").get_data(as_text=True)
            self.assertIn('<option value="远景开场">广角</option>', page)
            with patch.object(client, "chat", return_value='[{"title":"A"}]') as chat:
                self.run_op("board", chapter=0, count=1, style="", focus="远景开场，再切近景")
                self.assertIn("远景开场，再切近景", chat.call_args.args[1])

    def switch(self, key):
        response = self.client.post(
            "/api/comic/switch", data={"token": web.token, "chapter_key": key}
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()

    def test_bookshelf_migration_and_round_trip(self):
        import json

        cfg = config.settings
        old = dict(project_title="猫猫奇遇记", world_setting="小岛", style_guide="轻松",
                   characters={}, chapters=[dict(chapter_num=1, title="出发", script="正文")])
        cfg.story_save_path.write_text(json.dumps(old), encoding="utf8")
        cfg.session_state_path.write_text(json.dumps(dict(
            active_chapter_key="ch_1", current_outline="原大纲", draft_script="未定稿"
        )), encoding="utf8")
        cfg.output_dir.mkdir()
        image = cfg.output_dir / "old.png"
        Image.new("RGB", (64, 80), "blue").save(image)
        original = image.read_bytes()
        folder = cfg.data_dir / "comic_chapters"
        folder.mkdir()
        versions = [dict(version_id=status, raw_path=str(image), seed=n,
                         created_at="before", status=status)
                    for n, status in enumerate(("candidate", "keep", "redo"))]
        doc = dict(storyboard=[dict(id=1, title="海边", characters=[])],
                   manga_page=[dict(panel_id=1, title="海边", final_prompt="sea",
                                    negative_prompt="", core_tags="sea", width=64, height=80,
                                    characters=[], use_default_outfit=True, bubble="")],
                   panel_cache={"1": dict(active_version_id="keep", versions=versions)},
                   exports=[dict(path=str(image), layout="webtoon", created_at="before")])
        (folder / "ch_1.json").write_text(json.dumps(doc), encoding="utf8")
        listing = self.client.get("/api/projects").get_json()
        key = listing["active_project_id"]
        self.assertEqual(len(listing["projects"]), 1)
        self.assertEqual(listing["projects"][0]["title"], "猫猫奇遇记")
        self.assertIn("猫猫奇遇记", self.client.get("/?tab=shelf").get_data(as_text=True))
        first = cfg.data_dir / "projects" / key
        for path, dest in (
            (cfg.story_save_path, first / "story_save.json"),
            (cfg.session_state_path, first / "session_state.json"),
            (folder / "ch_1.json", first / "comic_chapters" / "ch_1.json"),
        ):
            self.assertEqual(dest.read_bytes(), path.read_bytes())

        headers = {"X-CSRF-Token": web.token}
        result = self.client.post("/api/projects", headers=headers, json=dict(
            title="第二部", world_setting="森林", style_guide="童话",
            content_scale="custom", custom_scale="日常"
        )).get_json()
        other = result["project_id"]
        self.assertNotEqual(key, other)
        self.assertEqual(result["session"]["panel_cache"], {})
        self.assertNotIn("draft_script", result["session"])
        self.assertEqual(result["project"]["content_scale"], "日常")
        self.assertEqual(self.client.post("/run/init", data=dict(
            token=web.token, project_id=key, title="误写", world="", style=""
        )).status_code, 409)
        self.run_op("init", project_id=other, title="第二部", world="山林", style="童话")
        self.run_op("edit_script", project_id=other, title="相遇", text="新的故事")
        with patch.object(client, "chat", side_effect=["摘要", '[{"title":"树下"}]', "tree"]):
            self.run_op("archive")
            self.run_op("board", count=1, style="", focus="")
            self.run_op("compile", panel=0, note="")
        with patch.object(renderer.gpu_client, "txt2img", return_value=(original, 12, 1)):
            self.run_op("render", panel=1, skip=1)
        self.run_op("layout", mode="none", layout="webtoon")
        state = storage.load_session()
        self.assertEqual(state["active_chapter_key"], "ch_1")
        self.assertEqual(Path(state["page_path"]).parent, cfg.output_dir / other)
        second_raw = Path(state["panel_cache"]["1"]["versions"][0]["raw_path"])
        self.assertEqual(second_raw.parent, cfg.output_dir / other)
        restored = self.client.post("/api/projects/switch", headers=headers,
                                    json={"project_id": key}).get_json()
        self.assertEqual(restored["project"], old)
        self.assertEqual(restored["session"]["draft_script"], "未定稿")
        for field in doc:
            key_in_session = {"storyboard": "current_storyboard", "manga_page": "current_manga_page"}.get(field, field)
            self.assertEqual(restored["session"][key_in_session], doc[field])
        with self.client.get("/image/panel/1?project_id=" + key) as response:
            self.assertEqual(response.data, original)
        self.assertEqual(self.client.get("/image/panel/1?project_id=" + other).status_code, 409)
        self.run_op("layout", mode="none", layout="b5")
        self.assertEqual(Path(storage.load_session()["page_path"]).parent, cfg.output_dir / key)
        self.assertEqual(self.client.delete("/api/projects/" + other).status_code, 403)
        self.assertEqual(self.client.delete("/api/projects/" + key, headers=headers).status_code, 200)
        self.assertEqual(storage.load_story()["world_setting"], "山林")
        self.assertEqual(storage.load_session()["current_storyboard"][0]["title"], "树下")
        self.assertEqual(self.client.delete("/api/projects/" + other, headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/projects").get_json()["projects"], [])
        self.assertEqual(self.client.get("/?tab=shelf").status_code, 200)
        self.assertTrue((cfg.data_dir / "trash" / other / "story_save.json").exists())
        self.assertTrue((cfg.output_dir / ".trash" / other / second_raw.name).exists())
        self.assertEqual(image.read_bytes(), original)
        self.assertTrue(cfg.story_save_path.exists())

    def test_edit_and_delete_archived_chapters(self):
        import json
        from comic_studio.llm import writing

        self.run_op("init", title="档案", world="", style="")
        headers = {"X-CSRF-Token": web.token}
        for num in (1, 2, 3):
            self.run_op("edit_script", title=f"标题{num}", text=f"正文{num}")
            with patch.object(client, "chat", side_effect=["概要", '[{"title":"镜头"}]', "tree"]):
                self.run_op("archive")
                self.run_op("board", count=1, style="", focus="")
                self.run_op("compile", panel=0, note="")
            image = BytesIO()
            Image.new("RGB", (40, 60), (num, 0, 0)).save(image, "PNG")
            image.seek(0)
            self.run_op("replace_image", panel=1, picture=(image, "pic.png"))
        root = storage.project_dir()
        folder = root / "comic_chapters"
        files = [folder / f"ch_{n}.json" for n in (1, 3)]
        for path in list(files):
            item = json.loads(path.read_bytes())["panel_cache"]["1"]
            files.append(Path(item["versions"][0]["raw_path"]))
        originals = {f: f.read_bytes() for f in files}
        api = "/api/chapters/2"
        self.assertEqual(self.client.put(api, json={"title": "x"}).status_code, 403)
        self.assertEqual(self.client.put(api, json={"text": " "}, headers=headers).status_code, 400)
        self.assertEqual(self.client.delete(api, json={"project_id": "other"}, headers=headers).status_code, 409)
        old = self.switch("ch_2")
        changed = self.client.put(api, json={"title": "新章节", "text": "新正文"}, headers=headers)
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.get_json()["summary"], "概要")
        new = json.loads((folder / "ch_2.json").read_bytes())
        self.assertEqual(new["title"], "新章节")
        self.assertTrue(new["board_stale"])
        for field in ("storyboard", "manga_page", "panel_cache"):
            self.assertEqual(new[field], old[field])
        self.assertIn("新正文", self.client.get("/?tab=story").get_data(as_text=True))
        for tab in ("board", "render"):
            self.assertIn("《新章节》", self.client.get("/?tab=" + tab).get_data(as_text=True))
        self.client.put(api, json={"summary": "手动摘要"}, headers=headers)
        summary_url = api + "/resummarize"
        with patch.object(client, "chat", return_value=""):
            self.assertEqual(self.client.post(summary_url, headers=headers).status_code, 502)
        self.assertEqual(storage.load_story()["chapters"][1]["summary"], "手动摘要")
        with patch.object(client, "chat", side_effect=["新摘要", '[{"title":"改后镜头"}]']) as chat:
            result = self.client.post(summary_url, headers=headers)
            self.assertEqual(result.get_json()["summary"], "新摘要")
            self.run_op("board", count=1, style="", focus="")
            for call in chat.call_args_list:
                self.assertIn("新正文", call.args[1])
        self.assertIn("新摘要", writing.build_long_memory(storage.load_story()))
        result = self.client.delete(api, headers=headers)
        self.assertEqual(result.get_json()["active_chapter_key"], "draft")
        self.assertEqual(storage.load_session()["active_chapter_key"], "draft")
        self.assertFalse((folder / "ch_2.json").exists())
        self.assertEqual(len(list(root.glob("deleted_chapters/*/ch_2.json"))), 1)
        self.assertEqual(self.client.delete(api, headers=headers).status_code, 404)
        with patch.object(client, "chat", side_effect=["大纲", "后续正文", "摘要"]) as chat:
            self.run_op("plan", idea="后续", cast="", tone="")
            self.run_op("script", title="", length="100字", direction="")
            self.run_op("archive")
            for call in chat.call_args_list[:2]:
                self.assertIn("第 4 章", call.args[1])
        self.assertEqual([ch["chapter_num"] for ch in storage.load_story()["chapters"]], [1, 3, 4])
        for f, data in originals.items():
            self.assertEqual(f.read_bytes(), data)
        self.assertEqual(self.client.delete("/api/chapters/3", headers=headers).status_code, 200)
        self.assertEqual(storage.load_session()["active_chapter_key"], "ch_4")

    def test_recycle_project_and_conflicting_chapter(self):
        import json

        headers = {"X-CSRF-Token": web.token}
        self.prepare_render()
        project_id = storage.load_session()["project_id"]
        def import_image(panel, color):
            buf = BytesIO()
            Image.new("RGB", (40, 60), color).save(buf, "PNG")
            buf.seek(0)
            self.run_op("replace_image", panel=panel, picture=(buf, "image.png"))

        import_image(1, "blue")
        import_image(1, "red")
        import_image(2, "orange")
        self.run_op("layout", mode="none", layout="webtoon")
        with patch.object(client, "chat", return_value="原摘要"):
            self.run_op("archive")
        folder = storage.project_dir() / "comic_chapters"
        old = json.loads((folder / "ch_1.json").read_bytes())
        self.assertEqual(self.client.delete("/api/chapters/1", headers=headers).status_code, 200)
        self.run_op("edit_script", title="新章节", text="新正文")
        with patch.object(client, "chat", side_effect=["新摘要", '[{"title":"新镜头"}]', "grass"]):
            self.run_op("archive")
            self.run_op("board", count=1, style="", focus="")
            self.run_op("compile", panel=0, note="")
        import_image(1, "green")
        current = (folder / "ch_1.json").read_bytes()
        extra = folder / "ch_2.json"
        extra.write_bytes(b'{"title":"detached"}')
        images = {p: p.read_bytes() for p in (config.settings.output_dir / project_id).glob("*.png")}
        self.assertEqual(len(images), 5)
        self.assertEqual(self.client.delete("/api/projects/" + project_id, headers=headers).status_code, 200)
        trash = self.client.get("/api/trash").get_json()
        self.assertEqual(trash["projects"][0]["project_id"], project_id)
        self.assertEqual(trash["chapters"], [])
        self.assertIn("恢复作品", self.client.get("/?tab=trash").get_data(as_text=True))
        url = f"/api/trash/projects/{project_id}/restore"
        self.assertEqual(self.client.post(url).status_code, 403)
        with patch.object(web.render_queue, "status", return_value={"running": True}):
            self.assertEqual(self.client.post(url, headers=headers).status_code, 409)
        self.assertEqual(self.client.post(url, headers=headers).status_code, 200)
        self.assertEqual(storage.load_session()["project_id"], project_id)
        item = self.client.get("/api/trash").get_json()["chapters"][0]
        self.assertEqual(item["restore_num"], 3)
        self.assertIn("预计恢复为第 3 章", self.client.get("/?tab=trash").get_data(as_text=True))
        url = "/api/trash/chapters/" + item["backup_id"] + "/restore"
        payload = {"project_id": project_id}
        self.assertEqual(self.client.post(url, json={"project_id":"stale"}, headers=headers).status_code, 409)
        with patch.object(storage, "save_story", side_effect=OSError("disk")):
            self.assertEqual(self.client.post(url, json=payload, headers=headers).status_code, 400)
        self.assertFalse((folder / "ch_3.json").exists())
        response = self.client.post(url, json=payload, headers=headers)
        self.assertEqual(response.get_json()["chapter_num"], 3)
        self.assertEqual(self.client.post(url, json=payload, headers=headers).status_code, 404)
        self.assertEqual(self.client.get("/api/trash").get_json()["chapters"], [])
        self.assertEqual(storage.load_session()["active_chapter_key"], "ch_1")
        self.assertEqual((folder / "ch_1.json").read_bytes(), current)
        self.assertEqual(extra.read_bytes(), b'{"title":"detached"}')
        restored = self.switch("ch_3")
        for field in ("storyboard", "manga_page", "panel_cache", "exports", "page_path"):
            self.assertEqual(restored[field], old[field])
        self.assertEqual(restored["chapter_num"], 3)
        for path, data in images.items():
            self.assertEqual(path.read_bytes(), data)
        with self.client.get("/image/panel/1?chapter_key=ch_3") as result:
            self.assertEqual(result.status_code, 200)

    def test_restore_original_number_and_block_occupied_project_output(self):
        headers = {"X-CSRF-Token": web.token}
        storage.init_story("测试")
        project_id = storage.load_session()["project_id"]
        for name in ("一", "二"):
            self.run_op("edit_script", title=name, text=name)
            with patch.object(client, "chat", return_value=name):
                self.run_op("archive")
        self.client.delete("/api/chapters/1", headers=headers)
        backup = self.client.get("/api/trash").get_json()["chapters"][0]
        self.client.post("/api/trash/chapters/" + backup["backup_id"] + "/restore",
                         headers=headers, json={"project_id":project_id})
        self.assertEqual([c["chapter_num"] for c in storage.load_story()["chapters"]], [1, 2])
        self.client.delete("/api/projects/" + project_id, headers=headers)
        occupied = config.settings.output_dir / project_id
        occupied.mkdir()
        (occupied / "existing.png").write_bytes(b"existing")
        result = self.client.post("/api/trash/projects/" + project_id + "/restore", headers=headers)
        self.assertEqual(result.status_code, 409)
        self.assertEqual((occupied / "existing.png").read_bytes(), b"existing")
        self.assertTrue(self.client.get("/api/trash").get_json()["projects"][0]["blocked"])

    def purge_request(self, suffix="", snapshot=None, **overrides):
        view = snapshot or self.client.get("/api/trash").get_json()
        body = dict(project_id=view["active_project_id"], revision=view["revision"],
                    confirmation="永久删除" if suffix else "清空回收站")
        body.update(overrides)
        return self.client.delete("/api/trash" + suffix, json=body,
                                  headers={"X-CSRF-Token": web.token})

    def test_permanent_delete_chapter_protects_shared_images(self):
        self.prepare_render()
        cfg = config.settings
        project_id = storage.load_session()["project_id"]
        output = cfg.output_dir / project_id
        unique, shared, exported, legacy, ref = (
            output / "unique.png", output / "shared.png", output / "page.png",
            cfg.output_dir / "legacy.png", cfg.refs_dir / "pilot.webp")
        for path in (unique, shared, exported, legacy, ref):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"preserve")
        state = storage.load_session()
        state["panel_cache"] = {"1": {"versions": [
            dict(version_id=str(n), raw_path=str(path), status="candidate")
            for n, path in enumerate((unique, shared, legacy, ref))
        ]}}
        state["exports"] = [{"path":str(exported)}]
        storage.save_session(state)
        with patch.object(client, "chat", return_value="摘要"):
            self.run_op("archive")
        storage.delete_chapter(1)
        state = storage.load_session()
        state["panel_cache"] = {"1": str(shared)}
        storage.save_session(state)
        view = self.client.get("/api/trash").get_json()
        key = view["chapters"][0]["backup_id"]
        suffix = "/chapters/" + key
        self.assertEqual(self.client.delete("/api/trash" + suffix).status_code, 403)
        self.assertEqual(self.purge_request(suffix, confirmation="").status_code, 400)
        self.assertEqual(self.purge_request(suffix, project_id="other").status_code, 409)
        self.assertEqual(self.purge_request("/chapters/unknown").status_code, 404)
        with patch.object(web.render_queue, "status", return_value={"running":True}):
            self.assertEqual(self.purge_request(suffix).status_code, 409)
        self.assertTrue(unique.exists())
        result = self.purge_request(suffix)
        self.assertEqual(result.get_json()["removed_images"], 2)
        self.assertFalse(unique.exists())
        self.assertFalse(exported.exists())
        self.assertFalse((storage.project_dir() / "deleted_chapters" / key).exists())
        for path in (shared, legacy, ref):
            self.assertEqual(path.read_bytes(), b"preserve")

    def test_empty_trash_scope_and_moved_output_references(self):
        cfg = config.settings
        storage.init_story("已删除作品")
        old = storage.load_session()["project_id"]
        for name in ("shared.png", "unique.png"):
            (cfg.output_dir / old / name).write_bytes(b"image")
        storage.init_story("另一本", new=True)
        other = storage.project_dir()
        self.run_op("edit_script", title="保留", text="保留")
        with patch.object(client, "chat", return_value="摘要"):
            self.run_op("archive")
        storage.delete_chapter(1)
        kept_backup = next(other.glob("deleted_chapters/*/chapter.json"))
        storage._save_json(other / "comic_chapters" / "draft.json", {
            "exports":[{"path":str(cfg.output_dir / old / "shared.png")}]
        })
        storage.init_story("当前", new=True)
        self.run_op("edit_script", title="待清空", text="正文")
        with patch.object(client, "chat", return_value="摘要"):
            self.run_op("archive")
        storage.delete_chapter(1)
        stale = self.client.get("/api/trash").get_json()
        self.client.delete("/api/projects/" + old, headers={"X-CSRF-Token":web.token})
        moved = cfg.output_dir / ".trash" / old
        self.assertEqual(self.purge_request(snapshot=stale).status_code, 409)
        self.assertEqual(self.purge_request(confirmation="永久删除").status_code, 400)
        self.assertTrue((moved / "unique.png").exists())
        bad = other / "comic_chapters" / "damaged.json"
        bad.write_bytes(b"{")
        self.assertEqual(self.purge_request().status_code, 409)
        self.assertTrue((moved / "unique.png").exists())
        bad.write_bytes(b"{}")
        response = self.purge_request()
        self.assertEqual(response.get_json()["deleted"], 2)
        self.assertFalse((cfg.data_dir / "trash" / old).exists())
        self.assertTrue(kept_backup.is_file())
        self.assertEqual((moved / "shared.png").read_bytes(), b"image")
        self.assertEqual((cfg.output_dir / old / "shared.png").read_bytes(), b"image")
        self.assertFalse((moved / "unique.png").exists())
        view = self.client.get("/api/trash").get_json()
        self.assertEqual((view["projects"],view["chapters"]), ([],[]))

    def test_permanent_delete_project_only(self):
        storage.init_story("删除")
        key = storage.load_session()["project_id"]
        (config.settings.output_dir / key / "generated.png").write_bytes(b"image")
        self.client.delete("/api/projects/" + key, headers={"X-CSRF-Token":web.token})
        self.assertEqual(self.purge_request("/projects/" + key).status_code, 200)
        self.assertFalse((config.settings.data_dir / "trash" / key).exists())
        self.assertFalse((config.settings.output_dir / ".trash" / key).exists())

    def test_chapter_round_trip(self):
        import json

        self.run_op("init", title="Comic", world="", style="")
        for num in (1, 2):
            self.run_op("edit_script", title=f"Episode {num}", text=f"Text {num}")
            with patch.object(client, "chat", return_value=f"Summary {num}"):
                self.run_op("archive")
        self.assertEqual(self.switch("ch_1")["storyboard"], [])

        def draw(color, seed, **args):
            buf = BytesIO()
            Image.new("RGB", (96, 120), color).save(buf, "PNG")
            with patch.object(
                renderer.gpu_client, "txt2img", return_value=(buf.getvalue(), seed, 1)
            ):
                self.run_op("render", skip=1, **args)

        def board(num):
            with patch.object(
                client, "chat", side_effect=[f'[{{"title":"shot {num}"}}]', f"tags{num}"]
            ) as chat:
                self.run_op("board", count=1, style="", focus="")
                self.assertIn(f"Text {num}", chat.call_args_list[0].args[1])
                self.run_op("compile", panel=0, note="")

        board(1)
        draw("red", 1, panel=1)
        draw("blue", 2, panel=1)
        draw("green", 3, panel=1)
        versions = storage.load_session()["panel_cache"]["1"]["versions"]
        self.run_op("version", panel=1, version_id=versions[1]["version_id"], status="keep")
        self.run_op("version", panel=1, version_id=versions[2]["version_id"], status="redo")
        self.run_op("layout", layout="webtoon", mode="none", width=480)
        root = storage.project_dir() / "comic_chapters"
        first = (root / "ch_1.json").read_bytes()
        self.assertEqual(self.switch("ch_2")["panel_cache"], {})
        board(2)
        draw("yellow", 4, panel=1)
        self.run_op("layout", layout="b5", mode="none")
        second = (root / "ch_2.json").read_bytes()
        self.assertEqual(first, (root / "ch_1.json").read_bytes())
        restored = self.switch("ch_1")
        self.assertEqual(restored, json.loads(first))
        self.assertEqual(restored["storyboard"][0]["title"], "shot 1")
        self.assertIn("tags1", restored["manga_page"][0]["final_prompt"])
        self.assertEqual(
            [v["status"] for v in restored["panel_cache"]["1"]["versions"]],
            ["candidate", "keep", "redo"],
        )
        for v in versions:
            self.assertTrue(Path(v["raw_path"]).name.startswith("ch1_panel1_"))
            with self.client.get(
                "/image/panel/1?version=" + v["version_id"] + "&chapter_key=ch_1"
            ) as resp:
                self.assertEqual(resp.data, Path(v["raw_path"]).read_bytes())
        self.assertIn("shot 1", self.client.get("/?tab=board").get_data(as_text=True))
        self.assertIn("ch1_webtoon_", restored["exports"][0]["path"])
        draw("white", 5, panel=1)
        self.run_op("layout", layout="b5", mode="none")
        now = storage.load_session()
        self.assertEqual(len(now["panel_cache"]["1"]["versions"]), 4)
        self.assertEqual(now["panel_cache"]["1"]["active_version_id"], versions[1]["version_id"])
        self.assertEqual([x["layout"] for x in now["exports"]], ["webtoon", "b5"])
        for i, entry in enumerate(now["exports"]):
            with self.client.get(f"/image/export/{i}?chapter_key=ch_1") as resp:
                self.assertEqual(resp.data, Path(entry["path"]).read_bytes())
            with Image.open(entry["path"]) as im:
                self.assertEqual(im.getpixel((130, 130)), (0, 0, 255))
        self.assertEqual(second, (root / "ch_2.json").read_bytes())
        listing = self.client.get("/api/comic/chapters").get_json()
        self.assertEqual(listing["active_chapter_key"], "ch_1")
        self.assertEqual([ch["drawn_count"] for ch in listing["chapters"]], [0, 1, 1])
        self.assertEqual(listing["chapters"][1]["export_count"], 2)
        self.assertEqual(
            self.client.post(
                "/run/reorder",
                data=dict(token=web.token, chapter_key="ch_2", panel=1, action="insert"),
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                "/api/comic/switch", data=dict(token=web.token, chapter_key="../x")
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/comic/switch", data=dict(chapter_key="draft")).status_code, 403
        )

    def test_archive_preserves_draft_when_viewing_another_chapter(self):
        import json

        self.run_op("init", title="Comic", world="", style="")
        self.run_op("edit_script", title="A", text="alpha")
        with patch.object(client, "chat", return_value="summary"):
            self.run_op("archive")
        self.run_op("edit_script", title="B", text="beta")
        with patch.object(client, "chat", side_effect=['[{"title":"draft scene"}]', "sky"]):
            self.run_op("board", count=1, style="", focus="")
            self.run_op("compile", panel=0, note="")
        for color in ("green", "blue"):
            image = BytesIO()
            Image.new("RGB", (96, 120), color).save(image, "PNG")
            image.seek(0)
            self.run_op("replace_image", panel=1, picture=(image, "picture.png"))
        self.run_op("layout", layout="webtoon", mode="none")
        root = storage.project_dir() / "comic_chapters"
        draft = json.loads((root / "draft.json").read_bytes())
        self.switch("ch_1")
        with patch.object(client, "chat", return_value="summary"):
            self.run_op("archive")
        pointer = json.loads(storage.session_path().read_bytes())
        self.assertEqual(pointer["active_chapter_key"], "ch_2")
        self.assertFalse(
            {
                "panel_cache",
                "current_storyboard",
                "current_manga_page",
                "exports",
                "page_path",
                "draft_script",
            }
            & pointer.keys()
        )
        self.assertFalse((root / "draft.json").exists())
        archived = json.loads((root / "ch_2.json").read_bytes())
        self.assertEqual(archived["title"], "B")
        for key in ("storyboard", "manga_page", "panel_cache", "exports", "page_path"):
            self.assertEqual(archived[key], draft[key])
        self.assertTrue(Path(archived["page_path"]).is_file())
        self.assertEqual(self.switch("draft")["panel_cache"], {})
        self.assertEqual(self.switch("ch_1")["storyboard"], [])

    def test_migrate_archived_board_and_export(self):
        import json

        p = storage.init_story("Legacy")
        p["chapters"] = [dict(chapter_num=i, title=str(i), script="old") for i in (1, 2)]
        storage.save_story(p)
        legacy = dict(
            draft_archived=True,
            board_chapter=1,
            current_storyboard=[{"id": 1}],
            current_manga_page=[{"panel_id": 1}],
            panel_cache={"1": "old.png"},
            page_path="page.png",
            strip={"layout": "b5"},
        )
        storage.session_path().write_text(json.dumps(legacy), encoding="utf8")
        listing = self.client.get("/api/comic/chapters").get_json()
        self.assertEqual(listing["active_chapter_key"], "ch_1")
        doc = self.switch("ch_1")
        self.assertEqual(doc["exports"][0]["path"], "page.png")
        self.assertEqual(doc["exports"][0]["layout"], "b5")
        self.assertEqual(doc["panel_cache"]["1"]["versions"][0]["status"], "keep")
        self.assertEqual(self.switch("ch_2")["exports"], [])

    def test_interrupted_archive_recovers(self):
        from comic_studio import workflow

        self.prepare_render()
        root = storage.project_dir() / "comic_chapters"
        with patch.object(client, "chat", return_value="summary"), patch.object(
            storage, "_finish_archive", side_effect=OSError("interrupted")
        ):
            with self.assertRaises(OSError):
                workflow.archive()
        self.assertTrue((root / "draft.json").is_file())
        restored = storage.load_session()
        self.assertEqual(restored["active_chapter_key"], "ch_1")
        self.assertEqual(len(restored["current_manga_page"]), 2)
        self.assertFalse((root / "draft.json").exists())
        self.assertNotIn("pending_archive", restored)

    def test_latest_chapter_fallback_and_json_switch(self):
        import json

        project = storage.init_story("Test")
        project["chapters"] = [dict(chapter_num=n, title=str(n), script=str(n)) for n in (1, 2)]
        storage.save_story(project)
        storage.session_path().write_text(
            json.dumps(
                {"draft_archived": True, "draft_script": "2", "current_storyboard": [{"id": 1}]}
            ),
            encoding="utf8",
        )
        self.assertEqual(storage.load_session()["active_chapter_key"], "ch_2")
        self.assertEqual(self.switch("ch_2")["storyboard"], [{"id": 1}])
        resp = self.client.post(
            "/api/comic/switch", json={"chapter_key": "ch_1"}, headers={"X-CSRF-Token": web.token}
        )
        self.assertEqual(resp.get_json()["chapter_key"], "ch_1")
        self.assertEqual(storage.load_session()["current_storyboard"], [])
