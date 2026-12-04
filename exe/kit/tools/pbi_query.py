"""Read-only queries on a Power BI project (TMDL model + PBIR report), printed compactly for the agents.

    py tools/pbi_query.py "<project>" summary                          counts, conventions, pages
    py tools/pbi_query.py "<project>" tables                           one line per table
    py tools/pbi_query.py "<project>" table "<name>"                   columns and relationships of one table
    py tools/pbi_query.py "<project>" measures [--table T] [--folder F] [--grep WORD]
    py tools/pbi_query.py "<project>" measure "<name>"                 DAX, dependencies, where it is used
    py tools/pbi_query.py "<project>" page "<folder or display name>"  visuals with position and fields
    py tools/pbi_query.py "<project>" visual "<page>" "<visual>"       one visual in detail
    py tools/pbi_query.py "<project>" where-used "<Table[Column] | [Measure] | measure name>"
    py tools/pbi_query.py "<project>" slots                            page grid in pixels (JSON)
    py tools/pbi_query.py "<project>" spec-example                     the shape of an analyst spec

Never prints real data (there is none in the files), never prints credentials, never writes anything.
Output is one line per item; raw files are never dumped. Exit 0, 1 when something was not found, 2 when the
folder is not a project.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pbi_model as pm  # noqa: E402
import gen_docs  # noqa: E402


class NotFound(Exception):
    pass


# --------------------------------------------------------------------------- context

def load(path):
    project = pm.find_project(path)
    cfg = pm.load_config(project)
    model = pm.load_model(project["model_dir"])
    report = pm.load_report(project["report_dir"])
    purposes = gen_docs.read_purposes(os.path.join(project["root"], "docs", "PAGES.md"))
    return {"project": project, "cfg": cfg, "model": model, "report": report, "idx": pm.model_index(model),
            "purposes": purposes}


def table_kind(t):
    part = t["partitions"][0] if t["partitions"] else None
    if t["measures"] and len(t["columns"]) <= 1 and all(c["hidden"] for c in t["columns"]):
        return "measures"
    kind = part.get("partition_kind", "") if part else ""
    return {"m": "Power Query", "calculated": "DAX table"}.get(kind, kind or "?")


def all_measures(model):
    return [(t, m) for t in model["tables"] for m in t["measures"]]


def find_measure(ctx, name):
    name = name.strip().strip("[]")
    rows = all_measures(ctx["model"])
    for t, m in rows:
        if m["name"] == name:
            return t, m
    low = name.lower()
    hits = [(t, m) for t, m in rows if m["name"].lower() == low]
    if len(hits) == 1:
        return hits[0]
    hits = [(t, m) for t, m in rows if low in m["name"].lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise NotFound("several measures match \"%s\": %s" % (name, ", ".join(m["name"] for _t, m in hits[:12])))
    raise NotFound("no measure named \"%s\" (try: measures --grep <word>)" % name)


def find_table(ctx, name):
    for t in ctx["model"]["tables"]:
        if t["name"] == name:
            return t
    low = name.strip().strip("'").lower()
    hits = [t for t in ctx["model"]["tables"] if t["name"].lower() == low]
    if not hits:
        hits = [t for t in ctx["model"]["tables"] if low in t["name"].lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise NotFound("several tables match \"%s\": %s" % (name, ", ".join(t["name"] for t in hits)))
    raise NotFound("no table named \"%s\"" % name)


def page_name(page):
    return (page["json"] or {}).get("displayName", page["folder"])


def find_page(ctx, wanted):
    pages = ctx["report"]["pages"]
    for p in pages:
        if wanted in (p["folder"], page_name(p)):
            return p
    low = wanted.lower()
    hits = [p for p in pages if low in page_name(p).lower() or low in p["folder"].lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise NotFound("several pages match \"%s\": %s" % (wanted, "; ".join("%s (%s)" % (page_name(p), p["folder"]) for p in hits)))
    raise NotFound("no page \"%s\" (see: summary)" % wanted)


def find_visual(page, wanted):
    for v in page["visuals"]:
        if v["folder"] == wanted:
            return v
    low = wanted.lower()
    hits = [v for v in page["visuals"] if low in v["folder"].lower() or low in (pm.visual_title(v["json"]) or "").lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise NotFound("several visuals match \"%s\": %s" % (wanted, ", ".join(v["folder"] for v in hits)))
    raise NotFound("no visual \"%s\" on page %s" % (wanted, page["folder"]))


def field_label(f):
    if f["kind"] == "measure":
        return "[%s]" % f["name"]
    if f["kind"] == "param":
        return "field parameter %s" % f["table"]
    label = "%s[%s]" % (f["table"], f["name"])
    return "%s of %s" % (f["agg"], label) if f.get("agg") else label


def roles_text(vjson):
    roles = {}
    for f in pm.projections(vjson):
        label = field_label(f)
        if f.get("label"):
            label += " as \"%s\"" % f["label"]
        roles.setdefault(f["role"], []).append(label)
    return "; ".join("%s: %s" % (r, ", ".join(v)) for r, v in roles.items())


def usage_index(ctx):
    """Where fields are used in the report: {('measure', name) | ('column', table, col): [(page, visual, how)]}."""
    out = {}
    for page in ctx["report"]["pages"]:
        pn = page_name(page)
        for kind, table, name, _p in pm.all_field_refs(page["json"] or {}):
            key = ("measure", name) if kind == "measure" else ("column", table, name)
            out.setdefault(key, []).append((pn, page["folder"], "(page filter)", "filter"))
        for vis in page["visuals"]:
            vj = vis["json"]
            if not vj:
                continue
            seen = set()
            for f in pm.projections(vj):
                if f["kind"] == "param":
                    continue
                key = ("measure", f["name"]) if f["kind"] == "measure" else ("column", f["table"], f["name"])
                seen.add(key)
                out.setdefault(key, []).append((pn, page["folder"], vis["folder"], f["role"]))
            for kind, table, name, _p in pm.all_field_refs(vj):
                key = ("measure", name) if kind == "measure" else ("column", table, name)
                if key not in seen:
                    seen.add(key)
                    out.setdefault(key, []).append((pn, page["folder"], vis["folder"], "filter/sort/format"))
    return out


def measure_deps(ctx):
    """{name: {measures, tables, columns}} for every measure."""
    return {m["name"]: pm.dax_refs(m["expression"], ctx["idx"]) for _t, m in all_measures(ctx["model"])}


# --------------------------------------------------------------------------- commands

def cmd_summary(ctx, _args):
    p, cfg, model, report = ctx["project"], ctx["cfg"], ctx["model"], ctx["report"]
    kinds = {}
    for t in model["tables"]:
        kinds.setdefault(table_kind(t), []).append(t["name"])
    print("project: %s  (report %s, onboarded: %s)" % (os.path.basename(p["pbip"]), p["report_format"],
                                                        "yes" if cfg.get("onboarded") else "no"))
    print("tables: %d - %s" % (len(model["tables"]), "; ".join("%s: %s" % (k, ", ".join(v)) for k, v in kinds.items())))
    print("columns: %d  relationships: %d  measures: %d (table %s, helpers in \"%s\")"
          % (sum(len(t["columns"]) for t in model["tables"]), len(model["relationships"]),
             sum(len(t["measures"]) for t in model["tables"]), cfg.get("measure_table") or "?", cfg.get("helper_folder") or "-"))
    folders = {}
    for _t, m in all_measures(model):
        folders[m["props"].get("displayFolder", "") or "(no folder)"] = folders.get(m["props"].get("displayFolder", "") or "(no folder)", 0) + 1
    print("measure folders: " + ", ".join("%s (%d)" % (f, n) for f, n in sorted(folders.items())))
    print("page size: %dx%d  title language: %s  slots: slicer:n, card:1..5, main-left, main-right, bottom, table-full (see: slots)"
          % (cfg["page"]["width"], cfg["page"]["height"], cfg.get("title_language", "?")))
    print("pages: %d  (folder | kind | visuals | display name | purpose)" % len(report["pages"]))
    for page in report["pages"]:
        kind = "structured" if pm.is_structured(page["folder"]) else "legacy"
        if ((page["json"] or {}).get("pageBinding") or {}).get("type") == "Drillthrough":
            kind += ", drill-through"
        purpose = ctx["purposes"].get("folder:" + page["folder"], ctx["purposes"].get(page_name(page), ""))
        if len(purpose) > 160:
            purpose = purpose[:157] + "..."
        print("  %s | %s | %d | %s | %s" % (page["folder"], kind, len(page["visuals"]), page_name(page), purpose))
    return 0


def _related(ctx, table):
    out = []
    for r in ctx["model"]["relationships"]:
        if r["from_table"] == table:
            out.append("%s[%s] -> %s[%s]%s" % (r["from_table"], r["from_column"], r["to_table"], r["to_column"],
                                               " (both)" if r["both"] else ""))
        elif r["to_table"] == table:
            out.append("%s[%s] <- %s[%s]%s" % (r["to_table"], r["to_column"], r["from_table"], r["from_column"],
                                               " (both)" if r["both"] else ""))
    return out


def cmd_tables(ctx, _args):
    print("table | kind | columns (hidden) | measures | related tables")
    for t in ctx["model"]["tables"]:
        rel = sorted({r["to_table"] if r["from_table"] == t["name"] else r["from_table"]
                      for r in ctx["model"]["relationships"] if t["name"] in (r["from_table"], r["to_table"])})
        print("%s | %s | %d (%d) | %d | %s" % (t["name"], table_kind(t), len(t["columns"]),
                                               sum(1 for c in t["columns"] if c["hidden"]), len(t["measures"]), ", ".join(rel) or "-"))
    return 0


def cmd_table(ctx, args):
    t = find_table(ctx, args.name)
    print("table %s  (%s, file %s)" % (t["name"], table_kind(t), pm.rel(ctx["project"], t["file"])))
    if t["description"]:
        print("  " + t["description"])
    part = t["partitions"][0] if t["partitions"] else None
    if part and part.get("partition_kind") == "calculated":
        first = (part.get("expression") or "").strip().splitlines()
        print("  DAX source: " + (first[0][:120] if first else ""))
    print("columns (%d): name | type | hidden | description" % len(t["columns"]))
    for c in t["columns"]:
        print("  %s | %s | %s | %s" % (c["name"], c["props"].get("dataType") or "calculated",
                                       "hidden" if c["hidden"] else "", (c["description"] or "")[:100]))
    if t["measures"]:
        print("measures (%d): %s" % (len(t["measures"]), ", ".join(m["name"] for m in t["measures"][:60])
                                     + (" ..." if len(t["measures"]) > 60 else "")))
    rel = _related(ctx, t["name"])
    print("relationships: " + ("; ".join(rel) if rel else "none"))
    return 0


def cmd_measures(ctx, args):
    rows = all_measures(ctx["model"])
    if args.table:
        rows = [(t, m) for t, m in rows if t["name"].lower() == args.table.lower()]
    if args.folder:
        rows = [(t, m) for t, m in rows if args.folder.lower() in (m["props"].get("displayFolder", "")).lower()]
    if args.grep:
        words = [w.lower() for w in args.grep.split()]
        rows = [(t, m) for t, m in rows
                if all(w in (m["name"] + " " + m["description"] + " " + (m["expression"] or "")).lower() for w in words)]
    print("%d measures: name | table | folder | format | description" % len(rows))
    for t, m in rows:
        print("%s | %s | %s | %s | %s%s" % (m["name"], t["name"], m["props"].get("displayFolder", ""),
                                            m["props"].get("formatString", ""), "(hidden) " if m["hidden"] else "",
                                            (m["description"] or "")[:90]))
    return 0 if rows else 1


def cmd_measure(ctx, args):
    t, m = find_measure(ctx, args.name)
    print("measure [%s]  table %s  folder \"%s\"  format %s%s" % (m["name"], t["name"], m["props"].get("displayFolder", ""),
                                                                 m["props"].get("formatString", "") or "(none)",
                                                                 "  hidden" if m["hidden"] else ""))
    print("file: %s line %d" % (pm.rel(ctx["project"], t["file"]), m["line"]))
    print("description: " + (m["description"] or "(none)"))
    print("DAX:")
    for line in (m["expression"] or "").splitlines():
        print("    " + line)
    deps = pm.dax_refs(m["expression"], ctx["idx"])
    print("depends on: " + (", ".join(["[%s]" % x for x in deps["measures"]] + ["%s[%s]" % c for c in deps["columns"]]) or "nothing"))
    users = [n for n, d in measure_deps(ctx).items() if m["name"] in d["measures"]]
    print("used by measures: " + (", ".join("[%s]" % u for u in users) or "none"))
    uses = usage_index(ctx).get(("measure", m["name"]), [])
    print("shown on: " + ("; ".join("%s / %s (%s)" % (pn, vis, how) for pn, _f, vis, how in uses) or "no visual"))
    return 0


def _page_filters(page_json):
    refs = []
    for kind, table, name, _p in pm.all_field_refs((page_json or {}).get("filterConfig") or {}):
        label = "[%s]" % name if kind == "measure" else "%s[%s]" % (table, name)
        if label not in refs:
            refs.append(label)
    return refs


def cmd_page(ctx, args):
    page = find_page(ctx, args.name)
    pj = page["json"] or {}
    kind = "structured" if pm.is_structured(page["folder"]) else "legacy (never re-laid out)"
    print("page %s  \"%s\"  %sx%s  %s  %d visuals" % (page["folder"], page_name(page), pj.get("width"), pj.get("height"),
                                                    kind, len(page["visuals"])))
    purpose = ctx["purposes"].get("folder:" + page["folder"], ctx["purposes"].get(page_name(page), ""))
    if purpose:
        print("purpose: " + purpose)
    pf = _page_filters(pj)
    if pf:
        print("page filters on: " + ", ".join(pf))
    rows = []
    for vis in page["visuals"]:
        vj = vis["json"]
        if not vj:
            print("  %s: unreadable (%s)" % (vis["folder"], vis["error"]))
            continue
        p = pm.position(vj)
        rows.append((p["y"] or 0, p["x"] or 0, vis["folder"], pm.visual_type(vj) or "?", p, pm.visual_title(vj), roles_text(vj)))
    print("%-24s %-20s %5s %5s %6s %6s %5s  %s" % ("visual", "type", "x", "y", "width", "height", "z", "title | fields"))
    for _y, _x, name, vtype, p, title, fields in sorted(rows, key=lambda r: (r[0], r[1])):
        print("%-24s %-20s %5g %5g %6g %6g %5s  %s | %s" % (name, vtype[:20], p["x"], p["y"], p["width"], p["height"],
                                                          p["z"], title or "(no title)", fields))
    return 0


def cmd_visual(ctx, args):
    page = find_page(ctx, args.page)
    vis = find_visual(page, args.visual)
    vj = vis["json"]
    if not vj:
        print("visual %s is not valid JSON: %s" % (vis["folder"], vis["error"]))
        return 1
    p = pm.position(vj)
    print("visual %s on page %s (%s)" % (vis["folder"], page["folder"], page_name(page)))
    print("type: %s   title: %s" % (pm.visual_type(vj), pm.visual_title(vj) or "(none)"))
    print("position: x=%s y=%s width=%s height=%s z=%s tabOrder=%s" % (p["x"], p["y"], p["width"], p["height"], p["z"], p["tabOrder"]))
    print("fields: " + (roles_text(vj) or "(none)"))
    try:
        sort = vj["visual"]["query"]["sortDefinition"]["sort"]
        parts = []
        for s in sort:
            f = pm.field_of(s.get("field"))
            parts.append("%s %s" % (field_label(f) if f else "?", s.get("direction", "")))
        print("sort: " + ", ".join(parts))
    except (KeyError, TypeError):
        pass
    refs = []
    for kind, table, name, _p in pm.all_field_refs(vj.get("filterConfig") or {}):
        label = "[%s]" % name if kind == "measure" else "%s[%s]" % (table, name)
        if label not in refs:
            refs.append(label)
    if refs:
        print("visual filters on: " + ", ".join(refs))
    objs = (vj.get("visual") or {}).get("objects") or {}
    if objs:
        print("formatting objects: " + ", ".join(sorted(objs)))
    print("file: " + pm.rel(ctx["project"], vis["file"]))
    return 0


def cmd_where_used(ctx, args):
    ref = args.ref.strip()
    m = re.match(r"^'?([^'\[]+)'?\[([^\]]+)\]$", ref)
    usage = usage_index(ctx)
    deps = measure_deps(ctx)
    if m:
        table, col = m.group(1).strip(), m.group(2)
        if (table, col) not in ctx["idx"]["columns"]:
            raise NotFound("column %s[%s] does not exist" % (table, col))
        print("column %s[%s]" % (table, col))
        meas = [n for n, d in deps.items() if (table, col) in d["columns"]]
        key = ("column", table, col)
    else:
        _t, mo = find_measure(ctx, ref)
        print("measure [%s]" % mo["name"])
        meas = [n for n, d in deps.items() if mo["name"] in d["measures"]]
        key = ("measure", mo["name"])
    print("used by measures: " + (", ".join("[%s]" % x for x in meas) or "none"))
    uses = usage.get(key, [])
    print("used by visuals: " + ("; ".join("%s / %s (%s)" % (pn, vis, how) for pn, _f, vis, how in uses) or "none"))
    return 0


def cmd_slots(ctx, _args):
    print(json.dumps({"page": ctx["cfg"]["page"], "slots": pm.grid_slots(ctx["cfg"])}, indent=1))
    return 0


def cmd_spec_example(ctx, _args):
    for path in (os.path.join(ctx["project"]["root"], "docs", "templates", "spec_example.json"),
                 os.path.join(os.path.dirname(HERE), "docs", "templates", "spec_example.json")):
        if os.path.isfile(path):
            print(pm.read_text(path).rstrip())
            return 0
    print("spec_example.json not found")
    return 1


# --------------------------------------------------------------------------- main

def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Read-only queries on a Power BI project.")
    ap.add_argument("project")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    sub.add_parser("tables")
    sub.add_parser("table").add_argument("name")
    p = sub.add_parser("measures")
    p.add_argument("--table")
    p.add_argument("--folder")
    p.add_argument("--grep", help="words that must all appear in the name, description or DAX")
    sub.add_parser("measure").add_argument("name")
    sub.add_parser("page").add_argument("name")
    p = sub.add_parser("visual")
    p.add_argument("page")
    p.add_argument("visual")
    sub.add_parser("where-used").add_argument("ref")
    sub.add_parser("slots")
    sub.add_parser("spec-example")
    args = ap.parse_args()
    try:
        ctx = load(args.project)
        fn = {"summary": cmd_summary, "tables": cmd_tables, "table": cmd_table, "measures": cmd_measures,
              "measure": cmd_measure, "page": cmd_page, "visual": cmd_visual, "where-used": cmd_where_used,
              "slots": cmd_slots, "spec-example": cmd_spec_example}[args.cmd]
        return fn(ctx, args)
    except pm.ProjectError as e:
        print("ERROR: %s" % e)
        return 2
    except NotFound as e:
        print("NOT FOUND: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
