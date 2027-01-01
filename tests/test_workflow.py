from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from PIL import Image

from comic_studio import workflow, renderer, storage
from comic_studio.config import studio
from comic_studio.drawing import layout, gpu_client
from comic_studio.llm import client, storyboard


class WorkflowTests(TestCase):
    def setUp(self):
        self.state = {}
        self.story = {"chapters": []}
        for name, value in [
            ("load_session", self.state),
            ("load_story", self.story),
            ("save_session", None),
            ("save_story", None),
            ("archive_story", None),
        ]:
            mock = patch.object(storage, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_replan_and_archive(self):
        with patch.object(client, "chat", side_effect=["A", "draft A", "B", "summary"]):
            workflow.plan(idea="a", cast="Alice", tone="", recent=1)
            workflow.script(no_outline=False, direction="", length="100", title="a")
            workflow.plan(idea="b", cast="Bob", tone="", recent=1)
            workflow.archive()
        entry = self.story["chapters"][0]
        self.assertEqual(
            (entry["outline"], entry["cast"], entry["script"]), ("A", "Alice", "draft A")
        )
        self.assertEqual(self.state["current_outline"], "B")

    def test_partial_page(self):
        self.state["current_storyboard"] = [{"id": i} for i in range(1, 5)]
        with (
            TemporaryDirectory() as folder,
            patch.object(renderer, "ensure_dirs"),
            patch.object(renderer, "settings", output_dir=Path(folder)),
            patch.object(client, "chat", return_value="sky"),
            patch.object(gpu_client, "txt2img", return_value=(b"test", 1, 1)),
            patch.object(layout, "build_and_save_page") as assemble,
        ):
            for pid in (2, 1, 4, 3):
                workflow.compile_page(panel=pid, note="")
                renderer.render(
                    panel=pid,
                    style=None,
                    steps=1,
                    cfg=1,
                    seed=0,
                    ip_mult=0,
                    mode="none",
                    no_assemble=False,
                    report=lambda _: None,
                )
                if pid != 3:
                    assemble.assert_not_called()
                    with self.assertRaises(ValueError):
                        renderer.layout(mode="none")
            assemble.assert_called_once()
            self.assertEqual([x["panel_id"] for x in assemble.call_args.args[0]], [1, 2, 3, 4])

    def test_storyboard_validation(self):
        for text in ("[]", "[1]", '[{"characters":"Ann"}]', "not json"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                storyboard.parse_storyboard_json(text)
        example = '```json\n[{"title":"test",}]\n```'
        self.assertEqual(storyboard.parse_storyboard_json(example), [{"title": "test"}])

    def test_storyboard_json_boundaries(self):
        parse = storyboard.parse_storyboard_json
        # The old first-to-last bracket slice failed at exactly column 14.
        self.assertEqual(parse('["12345678"] [{"title":"镜头"}] [end]'), [{"title":"镜头"}])
        self.assertEqual(parse('{"title":"A","characters":["甲"]},\n{"title":"B"}')[1]["title"], "B")
        self.assertEqual(parse('{"scenes":[{"bubble":"等一下,]"}]}')[0]["bubble"], "等一下,]")
        for text in ('[{"title":"a"}] [{"title":"b"}]', '[{"title":"a"}', '[{"error":"invalid"}]'):
            with self.assertRaises(ValueError):
                parse(text)

    def test_layout_order_and_height(self):
        with patch.dict(
            studio.layout,
            page_w=244,
            margin_x=0,
            margin_y=0,
            col_gutter=4,
            row_gutter=0,
            border_w=0,
        ):
            for n in range(1, 7):
                page = layout.assemble_manga_page(
                    [(i, Image.new("RGB", (12, 12), (i, 0, 0))) for i in range(1, n + 1)]
                )
                self.assertEqual(page.height, 244 * n)
                for i in range(n):
                    self.assertEqual(page.getpixel((122, 244 * i + 122))[0], i + 1)
                    self.assertEqual(layout.get_manga_slot_size(i + 1, n)[:2], (768, 1024))

    def test_gpu_payloads(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(
                gpu_client,
                "settings",
                gpu_server_url="https://gpu.invalid",
                gpu_server_api_key="test",
            ),
            patch.object(gpu_client.requests, "post") as post,
        ):
            path = Path(folder) / "input.png"
            path.write_bytes(b"abc")
            post.return_value.json.return_value = {"image_b64": "YWJj", "seed": 42}
            result = gpu_client.txt2img("sky", width=768, ip_ref_path=path, ip_scale=0.5)
            self.assertEqual(result, (b"abc", 42, 1))
            self.assertEqual(post.call_args.args[0], "https://gpu.invalid/txt2img")
            payload = post.call_args.kwargs["json"]
            self.assertEqual((payload["width"], payload["ip_image_b64"]), (768, "YWJj"))
            gpu_client.img2img(path, "sky", strength=0.6)
            self.assertEqual(post.call_args.args[0], "https://gpu.invalid/img2img")
            payload = post.call_args.kwargs["json"]
            self.assertEqual((payload["strength"], payload["init_image_b64"]), (0.6, "YWJj"))
            self.assertNotIn("ip_image_b64", payload)

    def test_webtoon_spacing_and_border(self):
        panels = [
            (2, Image.new("RGB", (108, 108), "blue")),
            (1, Image.new("RGB", (108, 54), "red")),
        ]
        page = layout.webtoon(panels, border=True)
        self.assertEqual(page.size, (1080, 540 + 72 + 1080))
        self.assertEqual(page.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(page.getpixel((20, 20)), (255, 0, 0))
        self.assertEqual(page.getpixel((500, 610)), (255, 255, 255))
        self.assertEqual(page.getpixel((500, 650)), (0, 0, 255))
        self.assertEqual(layout.webtoon(panels).getpixel((0, 0)), (255, 0, 0))

    def test_b5_order(self):
        size, slots = layout._b5_slots(4)
        self.assertGreater(slots[1][0], slots[2][0])
        self.assertEqual(slots[1][1], slots[2][1])
        self.assertGreater(slots[3][1], slots[2][1])

    def test_bubble_safe_zone(self):
        from PIL import ImageChops

        raw = Image.new("RGB", (768, 1024), "blue")
        for mode in ["vertical", "horizontal"]:
            for style in ["normal", "jagged", "whisper", "narration"]:
                image = layout.draw_manga_bubble(
                    raw, "这是需要自动适应气泡大小、保持画面中心清晰的一段对白！", style=style, mode=mode
                )
                x, y, r, b = ImageChops.difference(image, raw).getbbox()
                self.assertGreater(x, 384)
                self.assertLess(r, 768)
                self.assertGreater(y, 0)
                self.assertLess(b, 512)
        with self.assertRaises(ValueError):
            layout.draw_manga_bubble(raw, "字" * 610)

    def test_director_count_mismatch(self):
        with patch.object(client, "chat", return_value='[{"title":"one"}]'), self.assertRaisesRegex(
            ValueError, "请求 4"
        ):
            storyboard.generate_storyboard({}, "story", 4)
