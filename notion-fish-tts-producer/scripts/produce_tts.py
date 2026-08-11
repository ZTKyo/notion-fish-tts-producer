from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from notion_fish_tts import infer_project_name, load_config, parse_chapters, produce_project


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate one Fish Audio WAV per narration chapter.")
    parser.add_argument("--input", required=True, help="UTF-8 Markdown or TXT exported from Notion")
    parser.add_argument("--config", help="YAML/JSON config; defaults to bundled config.example.yaml")
    parser.add_argument("--output", default="output", help="Parent output directory")
    parser.add_argument("--project-name", help="Override inferred project name")
    parser.add_argument("--enhanced-dir", help="Reviewed NN_*.md enhancements that must preserve source content")
    parser.add_argument("--chapter", help="Generate only one chapter number, e.g. 03")
    parser.add_argument("--resume", action="store_true", help="Skip verified successful chapter WAVs")
    parser.add_argument("--dry-run", action="store_true", help="Parse, enhance and validate without API calls")
    parser.add_argument("--test", action="store_true", help="Generate opening chapter only unless --chapter is supplied")
    parser.add_argument("--mock", action="store_true", help="Use deterministic local WAV generation; never call Fish API")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    input_path = Path(args.input)
    if input_path.suffix.lower() not in {".md", ".markdown", ".txt"}:
        raise SystemExit("--input must be Markdown or TXT")
    text = input_path.read_text(encoding="utf-8-sig")
    chapters = parse_chapters(text)
    skill_root = Path(__file__).resolve().parents[1]
    local_config = skill_root / "config.local.yaml"
    bundled_config = skill_root / "config.example.yaml"
    config = load_config(args.config or (local_config if local_config.exists() else bundled_config))
    project_name = args.project_name or infer_project_name(text, input_path)
    summary = produce_project(
        chapters,
        project_name,
        args.output,
        config,
        dry_run=args.dry_run,
        test_mode=args.test,
        chapter=args.chapter,
        resume=args.resume,
        mock=args.mock,
        enhanced_dir=args.enhanced_dir,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failure_count"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
