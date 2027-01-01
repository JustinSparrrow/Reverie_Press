from dataclasses import replace
from io import BytesIO
from pathlib import Path
import zipfile
from unittest.mock import patch

from PIL import Image

from comic_studio.drawing import layout as manga_layout
from comic_studio import config, web


def test_build_and_save_page_with_smart_slices(tmp_path):
    panel_cache = {}
    page_jobs = []
    # 5 panels of 100x200 each -> scaled to width=100, height=200 each, gap=20
    # 2 panels = 200 + 20 + 200 = 420 <= 500
    # 3 panels = 420 + 20 + 200 = 640 > 500 -> split between panel 2 and 3!
    # Expected groups: [1,2] (420), [3,4] (420), [5] (200)
    for pid in range(1, 6):
        p = tmp_path / f"p{pid}.png"
        Image.new("RGB", (100, 200), (pid * 40, 100, 150)).save(p)
        panel_cache[str(pid)] = {"raw_path": str(p)}
        page_jobs.append({"panel_id": pid, "bubble": ""})

    out_png = tmp_path / "ch1_webtoon_20270101_000000.png"
    info = {}
    result = manga_layout.build_and_save_page(
        page_jobs,
        panel_cache,
        out_png,
        mode="none",
        layout="webtoon",
        width=100,
        gap=20,
        slice_zip=True,
        slice_max_height=500,
        out_info=info,
    )
    assert result == out_png
    assert out_png.is_file()
    assert info["slice_count"] == 3
    slices_dir = Path(info["slices_dir"])
    assert slices_dir.is_dir()
    assert sorted(p.name for p in slices_dir.iterdir()) == ["01.jpg", "02.jpg", "03.jpg"]
    zip_path = Path(info["zip_path"])
    assert zip_path.name == "ch1_webtoon_20270101_000000_slices.zip"
    assert zip_path.is_file()

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        assert names == ["01.jpg", "02.jpg", "03.jpg"]
        for info_entry in zf.infolist():
            assert info_entry.compress_type == zipfile.ZIP_STORED
        heights = []
        for name in names:
            with Image.open(BytesIO(zf.read(name))) as im:
                assert im.size[0] == 100
                heights.append(im.size[1])
        assert heights == [420, 420, 200]


def test_web_export_preview_vs_forced_download(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    img_path = out_dir / "ch1_webtoon_test.png"
    zip_path = out_dir / "ch1_webtoon_test_slices.zip"
    Image.new("RGB", (60, 80), "white").save(img_path)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        buf = BytesIO()
        Image.new("RGB", (60, 80), "white").save(buf, format="JPEG", quality=95)
        zf.writestr("01.jpg", buf.getvalue())

    fake_settings = replace(config.settings, output_dir=out_dir)
    fake_state = {
        "project_id": "p1",
        "active_chapter_key": "ch_1",
        "exports": [
            {
                "path": str(img_path),
                "zip_path": str(zip_path),
                "zip_name": zip_path.name,
                "slice_count": 1,
                "layout": "webtoon",
            }
        ],
    }

    client = web.app.test_client()
    with (
        patch.object(web, "settings", fake_settings),
        patch.object(web.projects, "active_id", return_value="p1"),
        patch.object(web.storage, "load_session", return_value=fake_state),
    ):
        r_preview = client.get(
            "/image/export/0?project_id=p1&chapter_key=ch_1",
            headers={"Host": "localhost"},
        )
        assert r_preview.status_code == 200
        assert "attachment" not in (r_preview.headers.get("Content-Disposition") or "")

        r_dl = client.get(
            "/image/export/0?project_id=p1&chapter_key=ch_1&download=1",
            headers={"Host": "localhost"},
        )
        assert r_dl.status_code == 200
        cd = r_dl.headers.get("Content-Disposition") or ""
        assert "attachment" in cd
        assert "ch1_webtoon_test.png" in cd

        r_zip = client.get(
            "/image/export_zip/0?project_id=p1&chapter_key=ch_1&download=1",
            headers={"Host": "localhost"},
        )
        assert r_zip.status_code == 200
        cd_zip = r_zip.headers.get("Content-Disposition") or ""
        assert "attachment" in cd_zip
        assert "ch1_webtoon_test_slices.zip" in cd_zip


def test_api_open_export_dir_and_data_exports_serving(tmp_path):
    from comic_studio import renderer

    fake_settings = replace(config.settings, data_dir=tmp_path / "data", output_dir=tmp_path / "output")
    export_folder = fake_settings.data_dir / "projects" / "proj1" / "exports" / "ch_2"
    export_folder.mkdir(parents=True)
    img_path = export_folder / "ch2_webtoon_test.png"
    zip_path = export_folder / "ch2_webtoon_test_slices.zip"
    Image.new("RGB", (60, 80), "white").save(img_path)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        buf = BytesIO()
        Image.new("RGB", (60, 80), "white").save(buf, format="JPEG", quality=95)
        zf.writestr("01.jpg", buf.getvalue())

    fake_state = {
        "project_id": "proj1",
        "active_chapter_key": "ch_2",
        "exports": [
            {
                "path": str(img_path),
                "zip_path": str(zip_path),
                "zip_name": zip_path.name,
                "slice_count": 1,
                "layout": "webtoon",
            }
        ],
    }

    client = web.app.test_client()
    with (
        patch.object(web, "settings", fake_settings),
        patch.object(renderer, "settings", fake_settings),
        patch.object(web.projects, "active_id", return_value="proj1"),
        patch.object(web.storage, "load_session", return_value=fake_state),
        patch("os.startfile", create=True) as mock_startfile,
    ):
        assert renderer.export_dir("proj1", 2) == export_folder
        assert renderer.export_dir("proj1", "ch_2") == export_folder
        assert renderer.export_dir("proj1", 0) == fake_settings.data_dir / "projects" / "proj1" / "exports" / "draft"

        r_img = client.get("/image/export/0?project_id=proj1&chapter_key=ch_2&download=1", headers={"Host": "localhost"})
        assert r_img.status_code == 200
        assert "attachment" in (r_img.headers.get("Content-Disposition") or "")

        r_open = client.post(
            "/api/open_export_dir",
            json={"project_id": "proj1", "chapter_num": 2},
            headers={"Host": "localhost", "X-CSRF-Token": web.token},
        )
        assert r_open.status_code == 200
        assert r_open.get_json()["ok"] is True
        mock_startfile.assert_called_once_with(str(export_folder.resolve()))

        r_bad = client.post(
            "/api/open_export_dir",
            json={"project_id": "../escape", "chapter_num": 2},
            headers={"Host": "localhost", "X-CSRF-Token": web.token},
        )
        assert r_bad.status_code == 400


def test_panels_mode_exports_individual_jpgs_and_zip(tmp_path):
    out_dir = tmp_path / "data" / "projects" / "proj1" / "exports" / "ch_1"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    panel_cache = {}
    page_jobs = []
    for pid in range(1, 5):
        p = raw_dir / f"panel_{pid}.png"
        Image.new("RGB", (120, 160), (pid * 50, 90, 140)).save(p)
        panel_cache[str(pid)] = {"raw_path": str(p)}
        page_jobs.append({"panel_id": pid, "bubble": ""})

    info = {}
    first = manga_layout.build_and_save_page(
        page_jobs,
        panel_cache,
        out_dir / "ch1_panels_20270101_000000.png",
        mode="none",
        layout="panels",
        out_info=info,
    )
    assert first == out_dir / "01.jpg"
    assert not (out_dir / "ch1_panels_20270101_000000.png").exists()
    assert sorted(p.name for p in out_dir.glob("*.jpg")) == ["01.jpg", "02.jpg", "03.jpg", "04.jpg"]
    zip_path = out_dir / "ch_1_panels.zip"
    assert zip_path.is_file()
    assert info["zip_path"] == str(zip_path)
    assert info["slice_count"] == 4
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.namelist() == ["01.jpg", "02.jpg", "03.jpg", "04.jpg"]
        assert all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist())
        for name in zf.namelist():
            with Image.open(BytesIO(zf.read(name))) as im:
                assert im.size == (120, 160)
