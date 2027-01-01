"""CLI entry point for the local Comic Studio workflow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .drawing import gpu_client
from . import characters, renderer, storage, workflow, projects
from .config import studio


def _cmd_health(_: argparse.Namespace) -> None:
    info = gpu_client.check_health()
    print("✅ Colab GPU 服务连通正常：", json.dumps(info, ensure_ascii=False, indent=2))


def _cmd_init(args: argparse.Namespace) -> None:
    project = storage.init_story(args.title, args.world, args.style)
    print(f"✅ 已初始化/更新项目：《{project['project_title']}》 -> {storage.story_path()}")


def _cmd_status(_: argparse.Namespace) -> None:
    p = storage.load_story()
    print(f"📘 作品：《{p['project_title']}》 | 最后保存：{p.get('updated_at', '')}")
    print(f"🌌 世界观：{p.get('world_setting', '')}")
    _print_chars(p)
    print(f"📚 章节数：{len(p.get('chapters', []))}")
    for ch in p.get("chapters", [])[-5:]:
        print(f"   - 第{ch['chapter_num']}章《{ch['title']}》")


def _print_chars(project: dict) -> None:
    cards = characters.character_roster(project)
    print(f"角色库（{len(cards)} 人）")
    for name, card in cards.items():
        ref = card.get("ref_image")
        state = "纯标签" if not ref else ("参考图就绪" if Path(ref).is_file() else f"缺图 {ref}")
        print(f"  {name} | {card.get('type', '')} | {state}")


def _cmd_chars(args: argparse.Namespace) -> None:
    if args.import_from:
        characters.import_references(args.import_from)
    _print_chars(storage.load_story() if projects.active_id() else {})


def _cmd_add_char(args: argparse.Namespace) -> None:
    p = storage.load_story()
    char = characters.upsert_character(
        p,
        name=args.name,
        char_type=args.type,
        persona=args.persona,
        relation=args.relation,
        tags=args.tags,
        outfit=args.outfit,
        ref_image=args.ref,
        crop_left_ratio=args.crop_left,
    )
    storage.save_story(p)
    print(f"✅ 已保存角色【{args.name}】：参考图={char.get('ref_image') or '无'}")


def _cmd_styles(_: argparse.Namespace) -> None:
    for key, style in studio.styles.items():
        marker = "*" if key == studio.active else " "
        print(f"{marker} {key:<16} {style['name']}")
    print("* 为默认画风，可在 config/studio.yaml 中修改 active_style")


def _run(args):
    params = vars(args).copy()
    action = params.pop("action")
    params.pop("func")
    params.pop("command")
    result = action(**params)
    print(json.dumps(result, ensure_ascii=False, indent=2) if isinstance(result, list) else result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Comic Studio Local CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="检查 Colab GPU 服务连通性").set_defaults(func=_cmd_health)

    p_init = sub.add_parser("init", help="初始化或更新作品设定")
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--world", default="")
    p_init.add_argument("--style", default="")
    p_init.set_defaults(func=_cmd_init)

    sub.add_parser("status", help="查看当前项目进度").set_defaults(func=_cmd_status)

    p_char = sub.add_parser("add-char", help="新增或更新角色")
    p_char.add_argument("--name", required=True)
    p_char.add_argument("--type", default=studio.story["character_type"])
    p_char.add_argument("--persona", default="")
    p_char.add_argument("--relation", default="")
    p_char.add_argument("--tags", default="")
    p_char.add_argument("--outfit", default="")
    p_char.add_argument("--ref", default="")
    p_char.add_argument("--crop-left", type=float, default=None, help="例如三视图裁左侧正面可填 0.38")
    p_char.set_defaults(func=_cmd_add_char)

    p_plan = sub.add_parser("plan", help="生成章节大纲")
    p_plan.add_argument("--idea", required=True)
    p_plan.add_argument("--cast", default="")
    p_plan.add_argument("--tone", default="")
    p_plan.add_argument("--recent", type=int, default=studio.story["recent"])
    p_plan.set_defaults(func=_run, action=workflow.plan)

    p_script = sub.add_parser("script", help="起草/重抽章节正文")
    p_script.add_argument("--direction", default="")
    p_script.add_argument("--length", default=studio.story["chapter_length"])
    p_script.add_argument("--title", default="")
    p_script.add_argument("--no-outline", action="store_true")
    p_script.set_defaults(func=_run, action=workflow.script)

    sub.add_parser("archive", help="将当前草稿生成摘要并入库").set_defaults(func=_run, action=workflow.archive)

    p_sb = sub.add_parser("storyboard", help="拆解章节分镜 JSON")
    p_sb.add_argument("--chapter", type=int, default=0)
    p_sb.add_argument("--num-scenes", type=int, default=studio.story["num_scenes"])
    p_sb.add_argument("--style", default=studio.story["director_style"])
    p_sb.add_argument("--focus", default="")
    p_sb.set_defaults(func=_run, action=workflow.storyboard)

    p_cmp = sub.add_parser("compile", help="将分镜编译为英文 Danbooru 标签")
    p_cmp.add_argument("--panel", type=int, default=0, help="0=全部编译；>0=只编译指定格")
    p_cmp.add_argument("--note", default="")
    p_cmp.set_defaults(func=_run, action=workflow.compile_page)

    p_chars = sub.add_parser("chars", help="检查常驻角色与参考图")
    p_chars.add_argument("--import-from", type=Path, help="从目录导入同名参考图，不覆盖已有图片")
    p_chars.set_defaults(func=_cmd_chars)
    sub.add_parser("styles", help="列出画风预设").set_defaults(func=_cmd_styles)

    p_ren = sub.add_parser("render", help="调用 Colab GPU 渲染并拼页")
    p_ren.add_argument("--panel", type=int, default=0, help="0=渲染全部；>0=仅重抽指定格")
    p_ren.add_argument("--style", choices=list(studio.styles), help="仅本次使用该画风")
    p_ren.add_argument("--steps", type=int, default=studio.generation["steps"])
    p_ren.add_argument("--cfg", type=float, default=studio.generation["cfg"])
    p_ren.add_argument("--seed", type=int, default=studio.generation["seed"])
    p_ren.add_argument("--ip-mult", type=float, default=studio.generation["ip_mult"])
    p_ren.add_argument(
        "--mode", choices=["vertical", "horizontal", "none"], default=studio.layout["mode"]
    )
    p_ren.add_argument("--no-assemble", action="store_true")
    p_ren.set_defaults(func=_run, action=renderer.render)

    p_lay = sub.add_parser("layout", help="仅刷新气泡与 条漫长图（不调 GPU）")
    p_lay.add_argument(
        "--mode", choices=["vertical", "horizontal", "none"], default=studio.layout["mode"]
    )
    p_lay.set_defaults(func=_run, action=renderer.layout)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
