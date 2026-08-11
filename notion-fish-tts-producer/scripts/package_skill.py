from __future__ import annotations

import argparse
import zipfile
from pathlib import Path


EXCLUDED_PARTS = {"__pycache__", ".tmp", ".pytest_cache"}


def package_skill(skill_dir: Path, output_zip: Path) -> None:
    skill_dir = skill_dir.resolve()
    required = [skill_dir / "SKILL.md", skill_dir / "agents" / "openai.yaml"]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise SystemExit(f"missing required files: {', '.join(missing)}")
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file() or path.suffix == ".pyc" or EXCLUDED_PARTS.intersection(path.parts):
                continue
            archive.write(path, Path(skill_dir.name) / path.relative_to(skill_dir))
    with zipfile.ZipFile(output_zip, "r") as archive:
        names = archive.namelist()
        if not names or f"{skill_dir.name}/SKILL.md" not in names:
            raise SystemExit("package verification failed")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an installable Skill zip with one top-level directory.")
    parser.add_argument("skill_dir", nargs="?", default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", help="Destination zip; defaults beside the skill directory")
    args = parser.parse_args()
    skill_dir = Path(args.skill_dir)
    output = Path(args.output) if args.output else skill_dir.parent / f"{skill_dir.name}.zip"
    package_skill(skill_dir, output)
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
