"""Manga speech bubble renderer and vertical strip assembler (pure CPU / Pillow)."""

from __future__ import annotations

from io import BytesIO
import math
import os
import re
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from ..config import studio, settings


FRAMES = {"portrait": (768, 1024), "tall": (768, 1344), "square": (1024, 1024), "wide": (1216, 768)}


def get_manga_slot_size(idx: int, total: int, frame="portrait") -> tuple[int, int, str]:
    return (*FRAMES[frame], f"条漫第 {idx} 张 / 共 {total} 张")


def auto_bubble_layout(bubble_text: str, panel_id: int) -> tuple[str, str]:
    t = (bubble_text or "").strip()
    if any(k in t for k in ["！", "!"]):
        b_style = "jagged"
    elif any(k in t for k in ["...", "…"]):
        b_style = "whisper"
    else:
        b_style = "normal"
    corners = ["top-right", "top-left", "top-right", "top-left"]
    return b_style, corners[(panel_id - 1) % len(corners)]


def get_manga_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: list[str] = []
    if settings.font_path:
        candidates.append(settings.font_path)
    candidates.extend(
        [
            # Windows common CJK fonts
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\NotoSansCJK-Bold.ttc",
            # Linux / Colab fallbacks
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ]
    )
    font_file = next((p for p in candidates if os.path.exists(p)), None)
    if font_file:
        return ImageFont.truetype(font_file, size)
    return ImageFont.load_default()


def clean_manga_dialogue(text: str) -> str:
    t = text.strip()
    t = re.sub(r'^\s*[「『"“]|["”」』]\s*$', "", t)
    t = re.sub(r"\*[^*]+\*", "", t)
    t = re.sub(r"\.{2,}|…+", "…", t)
    t = re.sub(r"—+|-{2,}", "｜", t)
    return t.replace("~", "～").strip()


def split_vertical_columns(text: str, max_chars: int = 7) -> list[str]:
    no_head = set("，。、！？：；,.!?…")
    cols: list[str] = []
    cur = ""
    for ch in text:
        if ch in "\r\n":
            if cur:
                cols.append(cur)
                cur = ""
            continue
        if len(cur) >= max_chars:
            if ch in no_head and len(cur) <= max_chars + 1:
                cur += ch
                cols.append(cur)
                cur = ""
                continue
            cols.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        cols.append(cur)
    return cols or [text]


def wrap_horizontal_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_w: int,
) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in text:
        if ch in "\r\n":
            if cur:
                lines.append(cur)
                cur = ""
            continue
        if draw.textlength(cur + ch, font=font) <= max_w:
            cur += ch
        else:
            if cur:
                lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def draw_manga_bubble(
    panel_img: Image.Image,
    raw_text: str,
    *,
    style: str = "normal",
    corner: str = "top-right",
    mode: str = "vertical",
) -> Image.Image:
    text = clean_manga_dialogue(raw_text)
    if not text or mode == "none":
        return panel_img.copy()

    img = panel_img.convert("RGBA")
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Fit the full text box inside the shape's inscribed rectangle. Reserve
    # extra space for the valleys and peaks of jagged outlines.
    base_dim = min(w, h)
    margin = max(5, int(base_dim * 0.04))
    factor = {"jagged": 1.72, "narration": 1.0}.get(style, 1.48)
    max_w, max_h = int(w * 0.40), int(h * 0.40)
    if len(text) > 600:
        raise ValueError("单个气泡过长，请拆分对白。")
    for size in range(max(12, min(40, round(base_dim * 0.045))), 7, -1):
        font = get_manga_font(size)
        pad = max(6, round(size * 0.45))
        step = math.ceil(size * 1.28)
        if mode == "vertical":
            limit = max(1, min(10, int((max_h / factor - 2 * pad) / step)))
            cols = split_vertical_columns(text, limit)
            text_w = len(cols) * step
            text_h = max(map(len, cols)) * step
        else:
            h_lines = wrap_horizontal_lines(draw, text, font, max(1, int(max_w / factor) - 2 * pad))
            text_w = max(
                draw.textbbox((0, 0), line, font=font)[2]
                - draw.textbbox((0, 0), line, font=font)[0]
                for line in h_lines
            )
            text_h = len(h_lines) * step
        bw, bh = math.ceil((text_w + 2 * pad) * factor), math.ceil((text_h + 2 * pad) * factor)
        if bw <= max_w and bh <= max_h:
            break
    else:
        raise ValueError("对白超出气泡安全范围，请缩短对白或使用更大的原图。")

    if corner == "top-right":
        bx0, by0, tx_dir, ty_dir = w - bw - margin, margin, -1, 1
    elif corner == "top-left":
        bx0, by0, tx_dir, ty_dir = margin, margin, 1, 1
    elif corner == "bottom-right":
        bx0, by0, tx_dir, ty_dir = w - bw - margin, h - bh - margin, -1, -1
    else:
        bx0, by0, tx_dir, ty_dir = margin, h - bh - margin, 1, -1

    bx1, by1 = bx0 + bw, by0 + bh
    cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
    rx, ry = bw / 2.0, bh / 2.0

    outline_col = (18, 18, 22, 255)
    fill_col = (255, 255, 255, 246) if style != "whisper" else (255, 250, 252, 232)

    if style == "narration":
        draw.rectangle(
            [bx0, by0, bx1, by1], fill=(255, 253, 245, 242), outline=outline_col, width=4
        )
    elif style == "jagged":
        pts = []
        n_spikes = 26
        for k in range(n_spikes):
            ang = 2 * math.pi * k / n_spikes
            scale = 1.14 if (k % 2 == 0) else 0.89
            pts.append((cx + rx * scale * math.cos(ang), cy + ry * scale * math.sin(ang)))
        draw.polygon(pts, fill=fill_col, outline=outline_col)
        for k in range(len(pts)):
            draw.line([pts[k], pts[(k + 1) % len(pts)]], fill=outline_col, width=4)
    else:
        tip_x = cx + tx_dir * (rx * 1.05 + min(16, w * 0.025))
        tip_y = cy + ty_dir * (ry * 0.88 + min(16, h * 0.025))
        if style == "normal":
            base1 = (cx + tx_dir * rx * 0.25, cy + ty_dir * ry * 0.65)
            base2 = (cx + tx_dir * rx * 0.68, cy + ty_dir * ry * 0.25)
            draw.polygon([base1, base2, (tip_x, tip_y)], fill=fill_col, outline=outline_col)
            draw.line([base1, (tip_x, tip_y), base2], fill=outline_col, width=4)

        b_width = 4 if style == "normal" else 2
        draw.ellipse([bx0, by0, bx1, by1], fill=fill_col, outline=outline_col, width=b_width)

        if style == "normal":
            draw.ellipse([bx0 + 3, by0 + 3, bx1 - 3, by1 - 3], fill=fill_col)
            inner_b1 = (cx + tx_dir * rx * 0.20, cy + ty_dir * ry * 0.56)
            inner_b2 = (cx + tx_dir * rx * 0.58, cy + ty_dir * ry * 0.20)
            inner_tip = (tip_x - tx_dir * 7, tip_y - ty_dir * 7)
            draw.polygon([inner_b1, inner_b2, inner_tip], fill=fill_col)

    text_col = (20, 20, 25, 255)

    def centered(x, y, value):
        left, top, right, bottom = draw.textbbox((0, 0), value, font=font)
        draw.text((x - (left + right) / 2, y - (top + bottom) / 2), value, font=font, fill=text_col)

    if mode == "vertical":
        for col, characters in enumerate(cols):
            for row, ch in enumerate(characters):
                centered(
                    cx + text_w / 2 - (col + 0.5) * step, cy - text_h / 2 + (row + 0.5) * step, ch
                )
    else:
        for row, line in enumerate(h_lines):
            centered(cx, cy - text_h / 2 + (row + 0.5) * step, line)

    return Image.alpha_composite(img, overlay).convert("RGB")


def assemble_manga_page(panels_with_images, *, width=None, gap=None):
    """Compatibility for callers passing the old YAML page dimensions."""
    return webtoon(
        panels_with_images,
        width=width or studio.layout["page_w"],
        gap=studio.layout["row_gutter"] if gap is None else gap,
    )


def webtoon(panels_with_images, *, width=1080, gap=72, border=False):
    """Stack full images in reading order, preserving each source aspect ratio."""
    if not panels_with_images:
        raise ValueError("请先绘制分镜。")
    if width < 1 or gap < 0:
        raise ValueError("无效的长图尺寸。")
    images = [im for _, im in sorted(panels_with_images, key=lambda pair: pair[0])]
    heights = [max(1, round(im.height * width / im.width)) for im in images]
    height = sum(heights) + gap * (len(images) - 1)
    if width * height > 80000000:
        raise ValueError("长图尺寸过大，请减小导出宽度。单张原图已保留。")
    page = Image.new("RGB", (width, height), "white")
    y = 0
    for im, h in zip(images, heights):
        page.paste(im.resize((width, h), Image.Resampling.LANCZOS), (0, y))
        if border:
            ImageDraw.Draw(page).rectangle(
                (0, y, width - 1, y + h - 1),
                outline="black",
                width=max(1, studio.layout["border_w"]),
            )
        y += h + gap
    return page


def _b5_slots(count):
    """Original wide rows with a right-to-left middle pair on 3/4 panel pages."""
    cfg = studio.layout
    w = cfg["page_w"]
    x, y = cfg["margin_x"], cfg["margin_y"]
    inner = w - 2 * x
    slots = []
    if count in (3, 4):
        first = inner * (704 if count == 4 else 768) // 1216
        slots.append((x, y, inner, first))
        y += first + cfg["row_gutter"]
        left = (inner - cfg["col_gutter"]) // 2
        right = inner - left - cfg["col_gutter"]
        height = left * 1024 // 768
        slots.extend([(w - x - right, y, right, height), (x, y, left, height)])
        y += height + cfg["row_gutter"]
    while len(slots) < count:
        h = inner * (768 if count == 4 else 832) // 1216
        slots.append((x, y, inner, h))
        y += h + cfg["row_gutter"]
    return (w, y - cfg["row_gutter"] + cfg["margin_y"]), slots


def save_webtoon_slices(
    panels_with_images,
    zip_path: Path,
    *,
    width: int = 1080,
    gap: int = 72,
    border: bool = False,
    slice_max_height: int = 5000,
    slices_dir: Path | None = None,
) -> dict:
    """Group panels at natural gaps without exceeding slice_max_height and pack as ZIP_STORED JPGs."""
    if not panels_with_images:
        raise ValueError("请先绘制分镜。")
    if width < 1 or gap < 0:
        raise ValueError("无效的长图尺寸。")
    max_h = max(1, int(slice_max_height))

    ordered = [im for _, im in sorted(panels_with_images, key=lambda pair: pair[0])]
    resized_heights = [max(1, round(im.height * width / im.width)) for im in ordered]

    groups: list[list[tuple[Image.Image, int]]] = []
    cur_group: list[tuple[Image.Image, int]] = []
    cur_height = 0
    for im, h in zip(ordered, resized_heights):
        next_h = h if not cur_group else (cur_height + gap + h)
        if cur_group and next_h > max_h:
            groups.append(cur_group)
            cur_group = [(im, h)]
            cur_height = h
        else:
            cur_group.append((im, h))
            cur_height = next_h
    if cur_group:
        groups.append(cur_group)

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if slices_dir is not None:
        slices_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for idx, group in enumerate(groups, 1):
            total_h = sum(h for _, h in group) + gap * (len(group) - 1)
            canvas = Image.new("RGB", (width, total_h), "white")
            y = 0
            for im, h in group:
                canvas.paste(im.resize((width, h), Image.Resampling.LANCZOS), (0, y))
                if border:
                    ImageDraw.Draw(canvas).rectangle(
                        (0, y, width - 1, y + h - 1),
                        outline="black",
                        width=max(1, studio.layout["border_w"]),
                    )
                y += h + gap
            buf = BytesIO()
            canvas.save(buf, format="JPEG", quality=95)
            jpg_bytes = buf.getvalue()
            filename = f"{idx:02d}.jpg"
            if slices_dir is not None:
                (slices_dir / filename).write_bytes(jpg_bytes)
            zf.writestr(filename, jpg_bytes)

    info = {
        "zip_path": str(zip_path),
        "zip_name": zip_path.name,
        "slice_count": len(groups),
    }
    if slices_dir is not None:
        info["slices_dir"] = str(slices_dir)
    return info


def build_and_save_page(
    manga_page_jobs,
    panel_cache,
    output_path,
    *,
    mode="vertical",
    layout="webtoon",
    width=1080,
    gap=72,
    border=False,
    slice_zip=False,
    slice_max_height=5000,
    out_info: dict | None = None,
):
    jobs = sorted(manga_page_jobs, key=lambda job: int(job["panel_id"]))
    if layout not in ("panels", "webtoon", "b5") or not jobs:
        raise ValueError("请检查排版模式与分镜。")
    if layout == "b5":
        size, slots = _b5_slots(len(jobs))
        if size[0] * size[1] > 80000000:
            raise ValueError("拼页过大，请减小配置中的页宽。")
        page = Image.new("RGB", size, "white")
    panels = []
    for index, job in enumerate(jobs):
        pid = int(job["panel_id"])
        path = Path(panel_cache.get(str(pid), {}).get("raw_path") or "")
        if not path.is_file():
            raise FileNotFoundError(f"第 {pid} 张尚未生成原图。")
        with Image.open(path) as image:
            raw = image.convert("RGB")
        if layout == "b5":
            # Crop the artwork before placing dialogue so the text is never cropped.
            x, y, w, h = slots[index]
            raw = ImageOps.fit(raw, (w, h), method=Image.Resampling.LANCZOS)
        try:
            panel = draw_manga_bubble(
                raw,
                job.get("bubble", ""),
                style=job.get("bubble_style", "normal"),
                corner=job.get("bubble_corner", "top-right"),
                mode=mode,
            )
        except ValueError as exc:
            raise ValueError(f"第 {pid} 张：{exc}") from exc
        if layout in ("panels", "webtoon"):
            if layout == "panels" and border:
                ImageDraw.Draw(panel).rectangle(
                    (0, 0, panel.width - 1, panel.height - 1),
                    outline="black",
                    width=max(1, studio.layout["border_w"]),
                )
            panels.append((pid, panel))
        else:
            page.paste(panel, (x, y))
            if border:
                ImageDraw.Draw(page).rectangle(
                    (x, y, x + w - 1, y + h - 1),
                    outline="black",
                    width=max(1, studio.layout["border_w"]),
                )
    if layout == "panels":
        out_dir = output_path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = out_dir / f"{out_dir.name}_panels.zip"
        first_path = None
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            for idx, (_, im) in enumerate(panels, 1):
                filename = f"{idx:02d}.jpg"
                file_path = out_dir / filename
                buf = BytesIO()
                im.save(buf, format="JPEG", quality=95)
                jpg_bytes = buf.getvalue()
                file_path.write_bytes(jpg_bytes)
                zf.writestr(filename, jpg_bytes)
                if first_path is None:
                    first_path = file_path
        if out_info is not None:
            out_info.update(
                {
                    "path": str(first_path),
                    "panels_dir": str(out_dir),
                    "zip_path": str(zip_path),
                    "zip_name": zip_path.name,
                    "slice_count": len(panels),
                }
            )
        return first_path
    if layout == "webtoon":
        page = webtoon(panels, width=width, gap=gap, border=border)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    page.save(output_path)
    if layout == "webtoon" and slice_zip:
        slices_dir = output_path.with_name(output_path.stem + "_slices")
        zip_path = output_path.with_name(output_path.stem + "_slices.zip")
        info = save_webtoon_slices(
            panels,
            zip_path,
            width=width,
            gap=gap,
            border=border,
            slice_max_height=slice_max_height,
            slices_dir=slices_dir,
        )
        if out_info is not None:
            out_info.update(info)
    return output_path
