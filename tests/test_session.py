import tempfile
import unittest
from pathlib import Path
from comic_studio import session, storage


class SessionTests(unittest.TestCase):
    def test_legacy_draft_survives_replanning(self):
        state = dict(draft_script="old", current_outline="A", current_cast="pilot")
        session.set_outline(state, dict(outline="B", cast="new", matched_cast=[]))
        self.assertEqual((state["draft_outline"], state["draft_cast"]), ("A", "pilot"))

    def test_invalidation(self):
        state = {}
        session.set_storyboard(state, [{"id": 1}, {"id": 2}], 0)
        jobs = [{"panel_id": 1}, {"panel_id": 2}]
        session.set_compiled_panels(state, jobs, 0)
        for pid in (1, 2):
            session.set_rendered_panel(state, pid, __file__, 1)
        self.assertTrue(session.page_ready(state))
        state["page_path"] = "old"
        session.set_compiled_panels(state, jobs, 1)
        self.assertIsNone(state["panel_cache"]["1"]["active_version_id"])
        self.assertEqual(len(state["panel_cache"]["1"]["versions"]), 1)
        self.assertIsNotNone(state["panel_cache"]["2"]["active_version_id"])
        self.assertNotIn("page_path", state)
        self.assertFalse(session.page_ready(state))
        session.set_draft(state, dict(title="new", script="new"), "")
        self.assertTrue(state["board_stale"])
        session.set_storyboard(state, [{"id": 1}], 1)
        session.set_draft(state, dict(title="next", script="next"), "")
        for key in ("current_manga_page", "panel_cache", "page_path", "board_stale"):
            self.assertNotIn(key, state)

    def test_atomic_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            storage._save_json(path, {"valid": True})
            before = path.read_bytes()
            with self.assertRaises(TypeError):
                storage._save_json(path, {"bad": object()})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_legacy_page_without_board(self):
        state = {
            "current_manga_page": [{"panel_id": 1, "final_prompt": "sky"}],
            "panel_cache": {"1": {"raw_path": __file__}},
        }
        self.assertTrue(session.page_ready(state))
        state["panel_cache"]["1"]["raw_path"] = ""
        self.assertFalse(session.page_ready(state))

    def test_history_and_reorder(self):
        state = {
            "panel_cache": {"1": {"raw_path": __file__, "seed": 3}, "2": __file__},
            "current_storyboard": [dict(id=1, title="one"), dict(id=2, title="two")],
            "current_manga_page": [dict(panel_id=1, title="one"), dict(panel_id=2, title="two")],
        }
        session.migrate(state)
        item = state["panel_cache"]["1"]
        self.assertEqual(session.version(item)["status"], "keep")
        vid = session.set_rendered_panel(state, 1, __file__, 22)
        self.assertEqual(session.version(item)["seed"], 3)
        session.select_version(state, 1, vid, "keep")
        self.assertEqual([v["status"] for v in item["versions"]], ["candidate", "keep"])
        session.reorder(state, 1, "down")
        session.reorder(state, 1, "insert")
        self.assertEqual([s["id"] for s in state["current_storyboard"]], [1, 2, 3])
        self.assertEqual([j["panel_id"] for j in state["current_manga_page"]], [1, 3])
        self.assertEqual(session.version(state["panel_cache"]["3"])["seed"], 22)
        self.assertFalse(session.page_ready(state))
        session.reorder(state, 2, "delete")
        self.assertEqual(state["current_manga_page"][1]["title"], "one")
        self.assertEqual(session.version(state["panel_cache"]["2"])["seed"], 22)
        self.assertTrue(session.page_ready(state))
        session.select_version(state, 2, vid, "candidate")
        self.assertFalse(session.page_ready(state))
        session.select_version(state, 2, vid, "redo")
        self.assertTrue(session.needs_redraw(item))
        session.set_rendered_panel(state, 2, __file__, 55)
        self.assertFalse(session.needs_redraw(item))
        self.assertEqual(session.version(item)["seed"], 55)
        self.assertEqual(len(item["versions"]), 3)
