"""Copy a Power BI project folder to a timestamped backup.

    py tools/backup_pbip.py "<project folder>" [--dest "<backup folder>"]

Default destination: <parent of the project>\\backups_bi\\<project folder name>_<YYYYMMDD_HHMMSS>
(backups_bi is created when missing). Prints one JSON line with the backup path.
Restore = replace the project folder with the backup copy (see docs/WORKFLOW.md).
"""
import argparse
import datetime
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbi_model as pm  # noqa: E402

BACKUP_DIR = "backups_bi"


def main():
    ap = argparse.ArgumentParser(description="Back up a Power BI project folder.")
    ap.add_argument("project", help="project folder (the one that holds the .pbip file)")
    ap.add_argument("--dest", help="exact backup folder to create (default: ..\\backups_bi\\<name>_<timestamp>)")
    args = ap.parse_args()
    try:
        project = pm.find_project(args.project)
    except pm.ProjectError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    root = project["root"]
    if args.dest:
        dest = os.path.abspath(args.dest)
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = os.path.join(os.path.dirname(root), BACKUP_DIR, "%s_%s" % (os.path.basename(root), stamp))
    if os.path.exists(dest):
        print(json.dumps({"ok": False, "error": "destination already exists: %s" % dest}, ensure_ascii=False))
        return 2
    inside = os.path.normcase(dest + os.sep).startswith(os.path.normcase(root + os.sep))
    if inside:
        print(json.dumps({"ok": False, "error": "the backup cannot be inside the project folder"}, ensure_ascii=False))
        return 2
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns("__pycache__"))
    files = size = 0
    for base, _dirs, names in os.walk(dest):
        for n in names:
            files += 1
            size += os.path.getsize(os.path.join(base, n))
    print(json.dumps({"ok": True, "backup": dest, "project": root, "files": files, "bytes": size}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
