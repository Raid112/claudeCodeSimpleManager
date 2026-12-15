"""Checks for terminal/projects.py (project suggestions, the one-time tarefas.json import) and
work_items.import_projects. A temp %LOCALAPPDATA% and temp project folders: the real store and
the real Docs/Projetos are never touched.
Run: python tests/projects_check.py
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_passed = 0
_failed = 0


def check(name: str, cond: bool, extra="") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ok   {name}")
    else:
        _failed += 1
        print(f"  FAIL {name}  {extra}")


def project_of(work_items, wi_id: str):
    return next(i for i in work_items.load_store()["items"] if i["id"] == wi_id).get("project")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="projects_check_"))
    os.environ["LOCALAPPDATA"] = str(tmp / "appdata")
    from terminal import projects, work_items

    try:
        # ---- 1. suggestions: folders with a projeto.json, in the configured dir ----
        base = tmp / "Projetos"
        for name, has_json in (("Onboarding", True), ("NfceAtivacao", True), ("tdtGuild", True),
                               ("apresentacoes", False), ("comentarios", False)):
            (base / name).mkdir(parents=True)
            if has_json:
                (base / name / "projeto.json").write_text("{}", encoding="utf-8")
        (base / "tarefas.json").write_text("{}", encoding="utf-8")
        cfg = {"projects_dir": str(base)}
        check("1 only folders with projeto.json, sorted ignoring case",
              projects.list_project_names(cfg) == ["NfceAtivacao", "Onboarding", "tdtGuild"],
              projects.list_project_names(cfg))
        check("1 a missing dir is an empty list, not an error",
              projects.list_project_names({"projects_dir": str(tmp / "nope")}) == [])
        check("1 the default dir is Docs/Projetos when config names none",
              projects.projects_dir({}) == Path(projects.DEFAULT_PROJECTS_DIR)
              and projects.projects_dir(None) == Path(projects.DEFAULT_PROJECTS_DIR)
              and projects.projects_dir({"projects_dir": "  "}) == Path(projects.DEFAULT_PROJECTS_DIR)
              and projects.DEFAULT_PROJECTS_DIR.endswith(r"Docs\Projetos"))
        check("1 config.json can move it", projects.projects_dir(cfg) == base)

        # ---- 2. tarefas.json ----
        tarefas = tmp / "tarefas.json"
        tarefas.write_text(json.dumps({"_": "nota", "manual": {
            "CM-1": "Onboarding", "CM-2": "Other", "CM-3": "Closed", "CM-4": None,
            "CM-5": "   ", "CM-99": "Ghost", "nonsense": "Z"}}), encoding="utf-8")
        mapping = projects.read_tarefas(tarefas)
        check("2 read_tarefas returns the manual map and keeps null", mapping["CM-4"] is None and len(mapping) == 7)
        bad = tmp / "bad.json"
        bad.write_text(json.dumps({"auto": {}}), encoding="utf-8")
        try:
            projects.read_tarefas(bad)
            check("2 a file without \"manual\" is refused", False)
        except ValueError:
            check("2 a file without \"manual\" is refused", True)

        # ---- 3. import ----
        a = work_items.new_item("manual", "a")                    # CM-1, open, unset
        b = work_items.new_item("manual", "b", project="Existing")  # CM-2, open, already set
        c = work_items.new_item("manual", "c")                    # CM-3, will be done
        d = work_items.new_item("manual", "d")                    # CM-4, open, null in the file
        e = work_items.new_item("manual", "e")                    # CM-5, blank name in the file
        work_items.complete_item(c["id"])
        check("3 fixture numbers are CM-1..CM-5", [x["number"] for x in (a, b, c, d, e)] == [1, 2, 3, 4, 5])

        dry = work_items.import_projects(mapping, dry_run=True)
        check("3 dry run reports and writes nothing",
              dry["set"] == [("CM-1", "Onboarding"), ("CM-4", "-")] and project_of(work_items, a["id"]) is None
              and "projects_imported" not in work_items.load_store())
        check("3 the report separates kept, missing and invalid",
              dry["kept"] == ["CM-2"] and dry["missing"] == ["CM-3", "CM-99", "nonsense"] and dry["invalid"] == ["CM-5"], dry)

        done = work_items.import_projects(mapping)
        check("3 named task gets its project", project_of(work_items, a["id"]) == "Onboarding")
        check("3 null in the file becomes '-' (decided: outside any project)", project_of(work_items, d["id"]) == "-")
        check("3 a project already set is never overwritten", project_of(work_items, b["id"]) == "Existing")
        check("3 a done task with that number is not touched", project_of(work_items, c["id"]) is None)
        check("3 a blank name leaves the task unlinked", project_of(work_items, e["id"]) is None)
        check("3 the real run reports what the dry run did", done["set"] == dry["set"] and not done["already"])
        check("3 the run records itself in the store",
              work_items.load_store().get("projects_imported", {}).get("set") == 2)

        work_items.set_project(d["id"], None)   # the user un-links it after the import
        again = work_items.import_projects(mapping)
        check("3 a second run is a no-op: what the user cleared stays cleared",
              again["already"] and again["set"] == [] and project_of(work_items, d["id"]) is None, again)
        forced = work_items.import_projects(mapping, force=True)
        check("3 --force runs it again, still without overwriting",
              forced["set"] == [("CM-4", "-")] and forced["kept"] == ["CM-1", "CM-2"]
              and project_of(work_items, a["id"]) == "Onboarding" and project_of(work_items, b["id"]) == "Existing", forced)
        check("3 the import is in the work log",
              any(r.get("kind") == "project" and (r.get("detail") or {}).get("by") == "import"
                  for r in work_items.read_work_log() if r.get("wi") == a["id"]))

        # ---- 4. the command, as it will be run after the merge (own data dir) ----
        cli_data = tmp / "cli_appdata"
        env = {**os.environ, "LOCALAPPDATA": str(cli_data)}
        env.pop("CLAUDEMANAGER_TAB", None)
        seeded = subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); from terminal import work_items; "
             "work_items.new_item('manual', 'x'); work_items.new_item('manual', 'y')", str(ROOT)],
            env=env, capture_output=True, text=True, timeout=60)
        check("4 seeded a throwaway store", seeded.returncode == 0, seeded.stderr)
        small = tmp / "small.json"
        small.write_text(json.dumps({"manual": {"CM-1": "Onboarding", "CM-2": None}}), encoding="utf-8")

        def cli(*args):
            return subprocess.run([sys.executable, "-m", "terminal.projects", "import", "--file", str(small), *args],
                                  cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)

        dry_run = cli("--dry-run")
        check("4 --dry-run prints the plan and exits 0",
              dry_run.returncode == 0 and "would set CM-1 -> Onboarding" in dry_run.stdout
              and "would set CM-2 -> -" in dry_run.stdout and "dry run" in dry_run.stdout, dry_run.stdout + dry_run.stderr)
        real = cli()
        check("4 the real run sets them", real.returncode == 0 and "set CM-1 -> Onboarding" in real.stdout
              and "set 2, kept 0" in real.stdout, real.stdout + real.stderr)
        stored = json.loads((cli_data / "ClaudeManager" / "work_items.json").read_text(encoding="utf-8"))
        check("4 ...in the data dir it was pointed at",
              [i.get("project") for i in stored["items"]] == ["Onboarding", "-"], stored["items"])
        twice = cli()
        check("4 running it again says so and changes nothing",
              twice.returncode == 0 and "already imported" in twice.stdout, twice.stdout + twice.stderr)
        missing = subprocess.run([sys.executable, "-m", "terminal.projects", "import", "--file", str(tmp / "none.json")],
                                 cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        check("4 an unreadable file is exit 1 with a message", missing.returncode == 1 and "cannot read" in missing.stderr,
              missing.stderr)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = projects.main(["import", "--file", str(small), "--dry-run", "--force"])
        check("4 main() takes argv for in-process use (here: forced past the marker, both tasks already linked)",
              code == 0 and "would set 0, kept 2" in buf.getvalue() and "dry run" in buf.getvalue(), buf.getvalue())

        print(f"\n{_passed} passed, {_failed} failed")
        return 1 if _failed else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
