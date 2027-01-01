import yaml
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from comic_studio.llm import client
from comic_studio import cli, characters
from comic_studio.drawing import layout as manga_layout, compiler
from comic_studio.llm import writing, storyboard
from comic_studio.config import PROJECT_ROOT, studio
from comic_studio.config import StudioConfig


class DrawingTests(unittest.TestCase):
    def test_templates_and_switch(self):
        responses = ["大纲", "正文", '[{"characters":["A"]}]', "garden, Garden, sky"]
        project = {"characters": {"A": {"ref_image": "sample.png"}}}
        with patch.object(client, "chat", side_effect=responses) as chat:
            writing.plan_chapter(project, "idea")
            writing.write_script(project, outline="outline")
            scenes = storyboard.generate_storyboard(project, "story", num_scenes=1)
            jobs = compiler.compile_manga_page(project, scenes)
            with (
                tempfile.TemporaryDirectory() as tmp,
                patch.object(cli.renderer, "ensure_dirs"),
                patch.object(cli.renderer, "settings", output_dir=Path(tmp)),
                patch.object(
                    cli.storage, "load_session", return_value={"current_manga_page": jobs}
                ),
                patch.object(cli.storage, "save_session"),
                patch.object(cli.gpu_client, "txt2img", return_value=(b"test", 42, 1)) as gpu,
            ):
                for name in ("manga_bw", "anime_tv"):
                    cli.main(
                        [
                            "render",
                            "--style",
                            name,
                            "--no-assemble",
                            "--seed",
                            "29",
                            "--ip-mult",
                            "2",
                        ]
                    )
                    args = gpu.call_args.kwargs
                    self.assertEqual(args["seed"], 42)
                    self.assertEqual(
                        args["ip_scale"], round(studio.weights["default_outfit"] * 2, 2)
                    )
                    self.assertEqual(args["prompt"].lower().count("garden"), 1)
                    self.assertEqual("monochrome" in args["prompt"], name == "manga_bw")
                    self.assertEqual("monochrome" in args["negative_prompt"], name != "manga_bw")
                self.assertEqual(chat.call_count, 4)
                jobs[0].pop("core_tags")
                with self.assertRaisesRegex(ValueError, "compile"):
                    cli.main(["render", "--style", "anime_tv", "--no-assemble"])
                cli.main(["render", "--no-assemble"])
                self.assertEqual(gpu.call_args.kwargs["prompt"], jobs[0]["final_prompt"])

    def test_custom_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "config"
            folder.mkdir()
            path = folder / "studio.yaml"
            data = yaml.safe_load((PROJECT_ROOT / "config/studio.yaml").read_text(encoding="utf8"))
            data["generation"] = dict(steps=19, cfg=4, seed=127, ip_mult=0.8)
            path.write_text(yaml.safe_dump(data), encoding="utf8")
            cfg = StudioConfig(folder)
            with patch.object(cli, "studio", cfg):
                parser = cli.build_parser()
                self.assertEqual(parser.parse_args(["render"]).steps, 19)
                self.assertEqual(parser.parse_args(["render", "--steps", "30"]).steps, 30)
            cfg.layout["page_w"] = 720
            with patch.object(manga_layout, "studio", cfg):
                page = manga_layout.assemble_manga_page(
                    [(i, Image.new("RGB", (10, 10))) for i in range(4)]
                )
                self.assertEqual(page.width, 720)
            data["generation"]["steps"] = 0
            path.write_text(yaml.safe_dump(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "steps"):
                StudioConfig(folder)

    def test_reference(self):
        self.assertEqual(
            characters.reference_scale(["A"], False, "a"), studio.weights["custom_outfit"]
        )
        self.assertEqual(characters.reference_scale(["A", "B"], True, "a"), studio.weights["multi"])
        self.assertEqual(characters.reference_scale(["A"], True, None), 0)

    def test_character_cache(self):
        preset = {"Pilot": {"ref_image": "pilot.webp", "tags": "glasses", "crop_left": 0.37}}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(studio, "roster", preset),
            patch.object(characters, "settings", refs_dir=Path(tmp) / "refs"),
            patch.object(client, "chat", return_value="glasses") as chat,
        ):
            jobs = compiler.compile_manga_page({}, [{"id": 1, "characters": ["Pilot"]}])
            self.assertIn("glasses", chat.call_args.args[1])
            self.assertIsNone(characters.resolve_reference(jobs[0]))
            src = Path(tmp) / "pilot.webp"
            Image.new("RGB", (100, 60)).save(src)
            characters.import_references(Path(tmp))
            cached = Path(characters.resolve_reference(jobs[0]))
            with Image.open(cached) as image:
                self.assertEqual(image.size, (37, 60))
            self.assertEqual(src.read_bytes(), (Path(tmp) / "refs" / src.name).read_bytes())
            card = {"tags": "other"}
            self.assertEqual(
                characters.character_roster({"characters": {"Pilot": card}})["Pilot"],
                {"tags": "other", "persona": "", "relation": ""},
            )

    def test_legacy_yaml(self):
        source = yaml.safe_load((PROJECT_ROOT / "config/studio.yaml").read_text(encoding="utf8"))
        source["roster"] = {"Pilot": {"relation": None}}
        for key in ("active_tone_level", "tone_levels"):
            source.pop(key, None)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "studio.yaml").write_text(yaml.safe_dump(source), encoding="utf8")
            cfg = StudioConfig(path)
            self.assertEqual(cfg.roster["Pilot"], {"persona": "", "relation": ""})
            self.assertEqual(cfg.tone_key({}), "")
            with patch.object(client, "studio", cfg):
                for template in client.RULE_FIELDS:
                    values = dict(
                        memory_context="m",
                        known_names="A",
                        next_ch_num=2,
                        director_style="s",
                        num_scenes=2,
                        crop_rule="c",
                    )
                    self.assertEqual(
                        client.load_template(template).format(**values),
                        client.render_template({}, template, **values),
                    )
