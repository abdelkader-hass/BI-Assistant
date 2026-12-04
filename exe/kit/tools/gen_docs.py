"""Regenerate the documentation that is derived from the project files.

    py tools/gen_docs.py "<project folder>"            rewrite Model_Documentation.html and the generated
                                                       regions of docs/MEASURES.md, DATA_MODEL.md, PAGES.md
    py tools/gen_docs.py "<project folder>" --check    change nothing; exit 1 when something is stale
    py tools/gen_docs.py "<project folder>" --dump-data out.json

Sources: the TMDL model, the PBIR report, tools/doc_template.html (HTML shell with the static prose)
and the "Purpose" column of the page table in docs/PAGES.md.
Generated regions in the markdown files sit between <!-- gen:NAME:begin --> and <!-- gen:NAME:end -->;
everything outside those markers is written by hand (or by the pbi-docs agent) and never touched.
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbi_model as pm  # noqa: E402

HTML_NAME = "Model_Documentation.html"
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "doc_template.html")
PROJECT_TEMPLATE = os.path.join("docs", "doc_template.html")  # per-project copy, preferred when present


# --------------------------------------------------------------------------- data

def type_label(raw):
    if raw in pm.TYPE_LABELS:
        return pm.TYPE_LABELS[raw]
    if (raw or "").startswith("InforiverFilter"):
        return "Inforiver filter (custom)"
    if (raw or "").startswith("massFilter"):
        return "Mass filter (custom)"
    return "%s (custom)" % raw if raw and re.search(r"[0-9A-F]{16,}$", raw) else (raw or "Visual")


def build_data(project, today=None):
    model = pm.load_model(project["model_dir"])
    report = pm.load_report(project["report_dir"])
    tables = []
    for t in model["tables"]:
        cols = []
        for c in t["columns"]:
            col = {"name": c["name"], "description": c["description"], "dataType": c["props"].get("dataType", ""),
                   "hidden": c["hidden"], "source": c["props"].get("sourceColumn", ""), "expression": c["expression"]}
            if c["props"].get("formatString"):
                col["format"] = c["props"]["formatString"]
            cols.append(col)
        meas = [{"name": m["name"], "description": m["description"], "expression": m["expression"] or "",
                 "folder": m["props"].get("displayFolder", ""), "format": m["props"].get("formatString", ""),
                 "hidden": m["hidden"]} for m in t["measures"]]
        part = t["partitions"][0] if t["partitions"] else None
        tables.append({"name": t["name"], "description": t["description"], "columns": cols, "measures": meas,
                       "sourceKind": part.get("partition_kind", "") if part else "",
                       "source": (part.get("expression") or "") if part else ""})
    expressions = [{"name": e["name"], "description": e["description"], "source": e["expression"] or ""}
                   for e in model["expressions"]]
    relationships = [{"name": r["name"], "from": "%s[%s]" % (r["from_table"], r["from_column"]),
                      "to": "%s[%s]" % (r["to_table"], r["to_column"]), "both": r["both"], "active": r["active"],
                      "cardinality": "%s-to-%s" % (r["from_cardinality"], r["to_cardinality"])}
                     for r in model["relationships"]]
    pages = []
    for page in report["pages"]:
        pj = page["json"] or {}
        visuals = []
        for vis in page["visuals"]:
            vj = vis["json"]
            if not vj:
                continue
            raw = pm.visual_type(vj)
            pos = pm.position(vj)
            fields = [{"role": f["role"], "kind": f["kind"], "table": f["table"], "name": f["name"],
                       "agg": f["agg"], "label": f["label"]} for f in pm.projections(vj)]
            visuals.append({"id": vis["folder"], "type": type_label(raw), "rawType": raw,
                            "title": pm.visual_title(vj), "y": float(pos["y"] or 0), "x": float(pos["x"] or 0),
                            "width": float(pos["width"] or 0), "height": float(pos["height"] or 0),
                            "fields": fields})
        visuals.sort(key=lambda v: (v["y"], v["x"]))
        pages.append({"id": page["folder"], "name": pj.get("displayName", page["folder"]),
                      "drillthrough": (pj.get("pageBinding") or {}).get("type") == "Drillthrough",
                      "structured": pm.is_structured(page["folder"]), "visuals": visuals})
    return {"generated": today or datetime.date.today().isoformat(), "tables": tables,
            "expressions": expressions, "relationships": relationships, "pages": pages}


# --------------------------------------------------------------------------- docs/PAGES.md purposes

def _cells(line):
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def read_purposes(pages_md):
    """Purposes from the first markdown table with 'Page' and 'Purpose' columns. Keys are the page folder when
    the table has a 'Folder' column (two pages may share a display name), and the display name as well."""
    if not os.path.isfile(pages_md):
        return {}
    lines = pm.split_lines(pm.read_text(pages_md))
    for i, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        head = [c.lower() for c in _cells(line)]
        if "page" in head and "purpose" in head:
            pi, ui = head.index("page"), head.index("purpose")
            fi = head.index("folder") if "folder" in head else None
            out = {}
            for row in lines[i + 2:]:
                if not row.strip().startswith("|"):
                    break
                cells = _cells(row)
                if len(cells) > max(pi, ui) and cells[ui]:
                    out.setdefault(cells[pi], cells[ui])
                    if fi is not None and len(cells) > fi and cells[fi]:
                        out["folder:" + cells[fi]] = cells[ui]
            return out
    return {}


# --------------------------------------------------------------------------- HTML

def template_path(project):
    own = os.path.join(project["root"], PROJECT_TEMPLATE)
    return own if os.path.isfile(own) else TEMPLATE


def render_html(project, data, purposes, cfg):
    template = pm.read_text(template_path(project))

    def embed(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    html = template.replace("__DATA_JSON__", embed(data))
    html = html.replace("__PURPOSE_JSON__", embed({k: v for k, v in purposes.items() if not k.startswith("folder:")}))
    html = html.replace("__PBIP_NAME__", os.path.basename(project["pbip"]))
    html = html.replace("__PROJECT_NAME__", cfg["title"])
    html = html.replace("__PROJECT_SUBTITLE__", " · " + cfg["subtitle"] if cfg.get("subtitle") else "")
    return html.replace("\r\n", "\n")


# --------------------------------------------------------------------------- markdown regions

def _md(text):
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def _depends(expr, measure_names, table_names):
    """(measures, tables) a DAX expression depends on (same scanner as check_pbip: comments and strings ignored)."""
    idx = {"measures": {n: "" for n in measure_names}, "tables": set(table_names), "columns": set()}
    refs = pm.dax_refs(expr, idx)
    return refs["measures"], refs["tables"]


def md_measures(data):
    names = {m["name"] for t in data["tables"] for m in t["measures"]}
    tnames = {t["name"] for t in data["tables"]}
    folders = {}
    for t in data["tables"]:
        for m in t["measures"]:
            folders.setdefault(m["folder"] or "(no folder)", []).append(dict(m, table=t["name"]))
    out = ["%d measures. Reference a measure in a visual with `Entity` = its table and `Property` = the exact name below." % len(names), ""]
    for folder in sorted(folders):
        hidden = all(m["hidden"] for m in folders[folder])
        out += ["### %s%s" % (folder, " (hidden helpers, never put them on a page)" if hidden else ""), "",
                "| Measure | Table | Format | Description | Depends on |", "|---|---|---|---|---|"]
        for m in folders[folder]:
            ms, ts = _depends(m["expression"], names - {m["name"]}, tnames)
            dep = ", ".join(["[%s]" % x for x in ms] + ts)
            out.append("| %s | %s | %s | %s | %s |" % (_md(m["name"]), _md(m["table"]), "`%s`" % m["format"] if m["format"] else "",
                                                    _md(m["description"]) or "*(no description)*", _md(dep)))
        out.append("")
    return "\n".join(out).rstrip()


def md_tables(data):
    out = []
    for t in sorted(data["tables"], key=lambda t: t["name"].lower()):
        if t["measures"] and all(c["hidden"] for c in t["columns"]) and len(t["columns"]) <= 1:
            continue  # a table that only holds measures
        kind = {"m": "Power Query", "calculated": "DAX calculated table"}.get(t["sourceKind"], t["sourceKind"])
        out += ["### %s" % t["name"], "", "%s *(%s)*" % (_md(t["description"]) or "*(no description)*", kind), "",
                "| Column | Type | Hidden | Description |", "|---|---|---|---|"]
        for c in t["columns"]:
            out.append("| %s | %s | %s | %s |" % (_md(c["name"]), c["dataType"] or "calculated",
                                               "hidden" if c["hidden"] else "", _md(c["description"])))
        out.append("")
    if not data["expressions"]:
        return "\n".join(out).rstrip()
    out += ["### Parameters and staging queries (expressions.tmdl, not loaded as tables)", "",
            "| Name | Kind | Description / value |", "|---|---|---|"]
    for e in data["expressions"]:
        is_param = "IsParameterQuery=true" in e["source"]
        value = (re.match(r'^"([^"]*)"', e["source"]) or [None, ""])[1] if is_param else ""
        out.append("| %s | %s | %s |" % (_md(e["name"]), "parameter" if is_param else "staging query",
                                      "`%s`" % value if is_param else _md(e["description"])))
    return "\n".join(out).rstrip()


def md_relationships(data):
    out = ["| Relationship | From | To | Cardinality | Filter direction |", "|---|---|---|---|---|"]
    for r in data["relationships"]:
        out.append("| %s | %s | %s | %s | %s%s |" % (_md(r["name"]), _md(r["from"]), _md(r["to"]), r["cardinality"],
                                             "both directions" if r["both"] else "single (one filters many)",
                                             "" if r["active"] else ", inactive"))
    return "\n".join(out)


def md_pages(data):
    out = []
    for n, p in enumerate(data["pages"], 1):
        tags = ["structured grid" if p["structured"] else "legacy layout"]
        if p["drillthrough"]:
            tags.append("drill-through")
        out += ["### %d. %s" % (n, p["name"]), "", "Folder `%s` - %s - %d visuals." % (p["id"], ", ".join(tags), len(p["visuals"])), "",
                "| Visual | Type | Title | x, y, w, h | Fields |", "|---|---|---|---|---|"]
        for v in p["visuals"]:
            roles = {}
            for f in v["fields"]:
                if f["kind"] == "measure":
                    label = "[%s]" % f["name"]
                elif f["kind"] == "param":
                    label = "field parameter %s" % f["table"]
                else:
                    label = "%s[%s]" % (f["table"], f["name"])
                    if f["agg"]:
                        label = "%s of %s" % (f["agg"], label)
                roles.setdefault(f["role"], []).append(label)
            fields = "; ".join("%s: %s" % (r, ", ".join(v_)) for r, v_ in roles.items())
            out.append("| %s | %s | %s | %g, %g, %g, %g | %s |" % (v["id"], v["rawType"] if len(v["rawType"] or "") < 24 else v["type"],
                                                               _md(v["title"] or ""), round(v["x"], 1) + 0.0, round(v["y"], 1) + 0.0,
                                                               round(v["width"], 1), round(v["height"], 1), _md(fields)))
        out.append("")
    return "\n".join(out).rstrip()


# --------------------------------------------------------------------------- compact indexes (in the hand-written docs)
# The full catalogues go to docs/generated/; the regions of DATA_MODEL.md, MEASURES.md and PAGES.md only hold a
# short index, so that reading the guidance costs little. Details come from `py tools/pbi_query.py`.

QUERY = "py tools/pbi_query.py \"<project>\""


def idx_measures(data):
    folders = {}
    for t in data["tables"]:
        for m in t["measures"]:
            folders.setdefault(m["folder"] or "(no folder)", []).append(m)
    n = sum(len(v) for v in folders.values())
    out = ["%d measures, by display folder (names only). Full catalogue with descriptions and dependencies: "
           "`docs/generated/MEASURES.md`. One measure with its DAX and where it is used: `%s measure \"<name>\"`; "
           "search: `%s measures --grep \"<words>\"`." % (n, QUERY, QUERY), ""]
    for folder in sorted(folders):
        ms = folders[folder]
        hidden = all(m["hidden"] for m in ms)
        out.append("- **%s**%s: %s" % (folder, " (hidden helpers, never on a page)" if hidden else "",
                                       ", ".join("[%s]" % m["name"] for m in ms)))
    return "\n".join(out)


def idx_tables(data):
    rel = {}
    for r in data["relationships"]:
        a, b = r["from"].split("[")[0], r["to"].split("[")[0]
        rel.setdefault(a, set()).add(b)
        rel.setdefault(b, set()).add(a)
    out = ["Every column of every table: `docs/generated/TABLES.md`, or `%s table \"<name>\"`." % QUERY, "",
           "| Table | Kind | Columns | Measures | Related to |", "|---|---|---|---|---|"]
    for t in sorted(data["tables"], key=lambda t: t["name"].lower()):
        if t["measures"] and all(c["hidden"] for c in t["columns"]) and len(t["columns"]) <= 1:
            kind = "measures"
        else:
            kind = {"m": "Power Query", "calculated": "DAX table"}.get(t["sourceKind"], t["sourceKind"])
        out.append("| %s | %s | %d | %d | %s |" % (_md(t["name"]), kind, len(t["columns"]), len(t["measures"]),
                                                  _md(", ".join(sorted(rel.get(t["name"], ())))) or "-"))
    if data["expressions"]:
        out.append("")
        out.append("Parameters and staging queries (not loaded as tables): " + ", ".join(_md(e["name"]) for e in data["expressions"]))
    return "\n".join(out)


def idx_pages(data):
    out = ["Every visual with its position and fields: `docs/generated/PAGES.md`, or `%s page \"<name>\"`." % QUERY, "",
           "| # | Page | Folder | Kind | Visuals |", "|---|---|---|---|---|"]
    for n, p in enumerate(data["pages"], 1):
        kind = "structured" if p["structured"] else "legacy"
        if p["drillthrough"]:
            kind += ", drill-through"
        out.append("| %d | %s | `%s` | %s | %d |" % (n, _md(p["name"]), p["id"], kind, len(p["visuals"])))
    return "\n".join(out)


REGIONS = [("docs/MEASURES.md", "measures", idx_measures),
           ("docs/DATA_MODEL.md", "tables", idx_tables),
           ("docs/DATA_MODEL.md", "relationships", md_relationships),
           ("docs/PAGES.md", "pages", idx_pages)]

GENERATED_DIR = os.path.join("docs", "generated")
GENERATED = [("TABLES.md", "Tables and columns", lambda d: md_tables(d) + "\n\n## Relationships\n\n" + md_relationships(d)),
             ("MEASURES.md", "Measures", md_measures),
             ("PAGES.md", "Pages and visuals", md_pages)]


def generated_text(title, body):
    return ("# %s (generated)\n\nWritten by `py tools/gen_docs.py` from the model and report files: do not edit. "
            "Read one item at a time with `%s`.\n\n%s\n" % (title, QUERY, body))


def replace_region(text, name, body):
    pattern = re.compile(r"(<!-- gen:%s:begin -->)(.*?)(<!-- gen:%s:end -->)" % (name, name), re.S)
    if not pattern.search(text):
        return None
    return pattern.sub(lambda m: m.group(1) + "\n" + body + "\n" + m.group(3), text, count=1)


# --------------------------------------------------------------------------- main

def _norm(text):
    text = text.replace("\r\n", "\n")
    return re.sub(r'"generated":"\d{4}-\d{2}-\d{2}"', '"generated":""', text)


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Regenerate the derived documentation of the Power BI project.")
    ap.add_argument("project")
    ap.add_argument("--check", action="store_true", help="do not write; exit 1 if a generated file is stale")
    ap.add_argument("--dump-data", metavar="FILE", help="also write the documentation data as JSON")
    args = ap.parse_args()
    try:
        project = pm.find_project(args.project)
    except pm.ProjectError as e:
        print("ERROR: %s" % e)
        return 2
    root = project["root"]
    try:
        cfg = pm.load_config(project)
    except pm.ProjectError as e:
        print("ERROR: %s" % e)
        return 2
    data = build_data(project)
    if args.dump_data:
        with open(args.dump_data, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    purposes = read_purposes(os.path.join(root, "docs", "PAGES.md"))
    for p in data["pages"]:
        p["purpose"] = purposes.get("folder:" + p["id"], purposes.get(p["name"], ""))
    missing = [p["name"] for p in data["pages"] if not p["purpose"]]

    outputs = {}  # path -> new text
    if os.path.isfile(template_path(project)):
        outputs[os.path.join(root, HTML_NAME)] = render_html(project, data, purposes, cfg)
    else:
        print("WARNING: %s not found, HTML not generated" % TEMPLATE)
    notes = []
    gdir = os.path.join(root, GENERATED_DIR)
    if os.path.isdir(os.path.join(root, "docs")):
        if not os.path.isdir(gdir) and not args.check:
            os.makedirs(gdir)
        for fname, title, fn in GENERATED:
            outputs[os.path.join(gdir, fname)] = generated_text(title, fn(data))
    for relpath, name, fn in REGIONS:
        path = os.path.join(root, relpath)
        if not os.path.isfile(path):
            notes.append("%s not found (region %s skipped)" % (relpath, name))
            continue
        current = outputs.get(path, pm.read_text(path).replace("\r\n", "\n"))
        new = replace_region(current, name, fn(data))
        if new is None:
            notes.append("%s has no <!-- gen:%s:begin/end --> markers (skipped)" % (relpath, name))
            continue
        outputs[path] = new

    stale = []
    for path, text in outputs.items():
        old = pm.read_text(path) if os.path.isfile(path) else ""
        if _norm(old) != _norm(text):
            stale.append(path)
            if not args.check:
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
    for n in notes:
        print("NOTE: %s" % n)
    if missing:
        print("NOTE: no purpose in docs/PAGES.md for page(s): %s" % ", ".join(missing))
    names = [pm.rel(project, p) for p in stale]
    if args.check:
        print("STALE: %s" % ", ".join(names) if names else "UP TO DATE")
        return 1 if names else 0
    print("updated: %s" % ", ".join(names) if names else "nothing to update (already current)")
    s = (len(data["tables"]), sum(len(t["measures"]) for t in data["tables"]), len(data["pages"]),
         sum(len(p["visuals"]) for p in data["pages"]))
    print("documented %d tables, %d measures, %d pages, %d visuals" % s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
