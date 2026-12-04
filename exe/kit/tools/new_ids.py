"""Identifiers for new model and report objects.

    py tools/new_ids.py guid [n]                      n fresh GUIDs for lineageTag (default 1)
    py tools/new_ids.py page "<slug>" [--project .]   next free page folder name, binding name, visual prefix
    py tools/new_ids.py check-name <name>             is this a valid structured page name?

Page names follow the existing structured pages: a{n}c0new0<slug>, exactly 20 letters/digits,
e.g. a3c0new0contrats0001. The page binding is the same name starting with b. Visuals of page n
are named d{n}_<role>, e.g. d3_card_actifs.
"""
import argparse
import json
import os
import re
import sys
import unicodedata
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbi_model as pm  # noqa: E402


def slugify(text):
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9]+", "0", text).strip("0")


def page_ids(project_path, slug):
    project = pm.find_project(project_path)
    pdir = os.path.join(project["report_dir"], "definition", "pages")
    existing = [n for n in os.listdir(pdir) if os.path.isdir(os.path.join(pdir, n))]
    bindings = set()
    for n in existing:
        try:
            bindings.add((pm.load_json(os.path.join(pdir, n, "page.json")).get("pageBinding") or {}).get("name"))
        except (OSError, ValueError):
            pass
    numbers = [int(m.group(1)) for m in (pm.STRUCTURED_PAGE.match(n) for n in existing) if m]
    n = max(numbers) + 1 if numbers else 1
    prefix = "a%dc0new0" % n
    body = slugify(slug) or "page"
    counter = 1
    while True:
        tail = str(counter)
        room = 20 - len(prefix) - len(tail)
        name = prefix + body[:room].ljust(room, "0") + tail
        binding = "b" + name[1:]
        if name not in existing and binding not in bindings:
            break
        counter += 1
    return {"page": name, "binding": binding, "visual_prefix": "d%d_" % n, "number": n,
            "folder": pm.rel(project, os.path.join(pdir, name))}


def main():
    ap = argparse.ArgumentParser(description="Generate identifiers for new Power BI objects.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("guid")
    g.add_argument("n", nargs="?", type=int, default=1)
    p = sub.add_parser("page")
    p.add_argument("slug", help="short page subject, e.g. \"backlog famille\"")
    p.add_argument("--project", default=".")
    c = sub.add_parser("check-name")
    c.add_argument("name")
    args = ap.parse_args()
    if args.cmd == "guid":
        for _ in range(max(1, args.n)):
            print(uuid.uuid4())
    elif args.cmd == "page":
        try:
            print(json.dumps(page_ids(args.project, args.slug)))
        except pm.ProjectError as e:
            print("ERROR: %s" % e)
            return 2
    else:
        ok = bool(re.match(r"^[A-Za-z0-9]{20}$", args.name))
        print("ok" if ok else "invalid: a page name is exactly 20 letters/digits (found %d characters)" % len(args.name))
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
