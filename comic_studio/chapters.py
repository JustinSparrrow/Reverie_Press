"""Convert the flat working state used by the pipeline to per-chapter documents."""
from pathlib import Path
from .session import migrate

FIELDS = {
    "current_storyboard": "storyboard",
    "current_manga_page": "manga_page",
    "panel_cache": "panel_cache",
    "exports": "exports",
    "page_path": "page_path",
    "strip": "strip",
    "bubble_mode": "bubble_mode",
    "board_stale": "board_stale",
}
LOCAL = set(FIELDS) | {"board_chapter"}


def globals_only(state):
    return {k: v for k, v in state.items() if k not in LOCAL}


def next_number(project):
    return max((ch["chapter_num"] for ch in project.get("chapters", [])), default=0) + 1


def catalog(project, state):
    titles = {"draft": (0, state.get("draft_title") or "未命名草稿")}
    for ch in project.get("chapters", []):
        n = int(ch["chapter_num"])
        titles[f"ch_{n}"] = (n, ch.get("title") or f"第{n}章")
    return titles


def legacy_key(state, titles):
    key = state.get("active_chapter_key")
    if key in titles:
        return key
    explicit = f"ch_{state.get('board_chapter')}"
    if explicit in titles:
        return explicit
    if not state.get("draft_archived") and (
        state.get("draft_script") or state.get("board_chapter") == 0
    ):
        return "draft"
    return max(titles, key=lambda k: titles[k][0])


def clear_draft(state):
    for key in ("draft_title", "draft_script", "draft_archived", "draft_cast", "draft_outline"):
        state.pop(key, None)


def document(state, key, metadata):
    number, title = metadata
    doc = {
        "chapter_key": key,
        "chapter_num": number,
        "title": title,
        "storyboard": [],
        "manga_page": [],
        "panel_cache": {},
        "exports": [],
    }
    for field, name in FIELDS.items():
        if state.get(field) is not None:
            doc[name] = state[field]
    migrate(doc)
    path = doc.get("page_path")
    if path and not any(entry["path"] == path for entry in doc["exports"]):
        doc["exports"].append(
            {
                "path": path,
                "layout": doc.get("strip", {}).get("layout", "webtoon"),
                "created_at": state.get("updated_at", ""),
            }
        )
    return doc


def open_document(raw, key, metadata):
    state = {field: raw[name] for field, name in FIELDS.items() if name in raw}
    doc = document(state, key, metadata)
    doc["updated_at"] = raw.get("updated_at", "")
    return doc


def bind(state, doc):
    clean = globals_only(state)
    clean.update(active_chapter_key=doc["chapter_key"], board_chapter=doc["chapter_num"])
    clean.update({key: doc[name] for key, name in FIELDS.items() if name in doc})
    return clean


def summary(doc):
    drawn = sum(
        any(Path(v["raw_path"]).is_file() for v in item["versions"])
        for item in doc["panel_cache"].values()
    )
    return dict(
        chapter_key=doc["chapter_key"],
        chapter_num=doc["chapter_num"],
        title=doc["title"],
        storyboard_count=len(doc["storyboard"]),
        compiled_count=len(doc["manga_page"]),
        drawn_count=drawn,
        keep_count=sum(bool(x.get("active_version_id")) for x in doc["panel_cache"].values()),
        has_export=bool(doc["exports"]),
        export_count=len(doc["exports"]),
        updated_at=doc.get("updated_at", ""),
    )


def prefix(state):
    return state.get("active_chapter_key", "draft").replace("ch_", "ch")
