"""
Projects a work item can belong to, and the one-time import of the old task -> project file.

A project is a folder with a projeto.json under the projects directory (config.json ->
"projects_dir", default DEFAULT_PROJECTS_DIR). The launcher only reads the folder names, to
suggest them when the user links a task; the name stored on the task is free text.

One-time import (run from the repo root, after the code with the `project` field is live):

    python -m terminal.projects import --dry-run     # what it would set, writes nothing
    python -m terminal.projects import               # does it; a second run changes nothing
    python -m terminal.projects import --file PATH   # another tarefas.json
    python -m terminal.projects import --force       # run again anyway (never overwrites a project)

It writes the real work_items.json (%LOCALAPPDATA%\\ClaudeManager), under the same locks as the app.
"""

import argparse
import json
import sys
from pathlib import Path

DEFAULT_PROJECTS_DIR = r"C:\Users\caioc\clones\Docs\Projetos"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"


def projects_dir(config: dict | None = None) -> Path:
    configured = (config or {}).get("projects_dir")
    return Path(configured if isinstance(configured, str) and configured.strip() else DEFAULT_PROJECTS_DIR)


def list_project_names(config: dict | None = None) -> list[str]:
    """Folder names under the projects dir that hold a projeto.json, sorted. Empty when the
    dir is missing or unreadable: suggestions are a convenience, never a failure."""
    try:
        return sorted((p.name for p in projects_dir(config).iterdir()
                       if p.is_dir() and (p / "projeto.json").is_file()), key=str.casefold)
    except OSError:
        return []


def read_tarefas(path: Path) -> dict:
    """The {"CM-33": "Onboarding" | None} map under "manual" in tarefas.json."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    manual = data.get("manual") if isinstance(data, dict) else None
    if not isinstance(manual, dict):
        raise ValueError(f"{path}: no \"manual\" object")
    return manual


def _load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m terminal.projects")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="link open tasks to projects from tarefas.json")
    imp.add_argument("--file", help="tarefas.json (default: <projects dir>/tarefas.json)")
    imp.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    imp.add_argument("--force", action="store_true", help="run even if it already ran once")
    args = parser.parse_args(argv)

    from terminal import work_items
    path = Path(args.file) if args.file else projects_dir(_load_config()) / "tarefas.json"
    try:
        mapping = read_tarefas(path)
    except (OSError, ValueError) as exc:
        print(f"cannot read {path}: {exc}", file=sys.stderr)
        return 1
    report = work_items.import_projects(mapping, dry_run=args.dry_run, force=args.force)
    if report["already"]:
        print("already imported once; nothing changed (--force runs it again, still without overwriting)")
        return 0
    verb = "would set" if args.dry_run else "set"
    for ref, value in report["set"]:
        print(f"{verb} {ref} -> {value}")
    for key, label in (("kept", "already has a project, kept"), ("missing", "no open task with that number"),
                       ("invalid", "not a usable project name")):
        for ref in report[key]:
            print(f"skip {ref}: {label}")
    print(f"{verb} {len(report['set'])}, kept {len(report['kept'])}, missing {len(report['missing'])}, "
          f"invalid {len(report['invalid'])}" + (" (dry run, nothing written)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
