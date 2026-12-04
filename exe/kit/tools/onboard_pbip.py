"""First-time setup of a Power BI project for the agents ("onboarding").

    py tools/onboard_pbip.py "<project folder>" --status    is this project known? prints JSON, changes nothing
    py tools/onboard_pbip.py "<project folder>"             prepare: conventions file, doc skeletons, facts report
    py tools/onboard_pbip.py "<project folder>" --facts     print the facts report only, changes nothing
    py tools/onboard_pbip.py "<project folder>" --finish    check that the docs are complete and mark the project as onboarded

Prepare never overwrites an existing file and never touches the model or the report. It writes into <project>/docs/:
  pbi_project.json        conventions detected in the project + the issues that existed before onboarding
  ONBOARDING_FACTS.md     what the tool measured: the starting point of the deep analysis
  DATA_MODEL.md, MEASURES.md, PAGES.md   skeletons with TODO(onboard) marks, catalogues filled by gen_docs.py
  LAYOUT.md, TMDL_RULES.md, templates/   copied from the toolkit (kit/docs), to adapt
  doc_template.html       shell of Model_Documentation.html, prose to write
The pbi-onboard agent then replaces every TODO(onboard) with what it learned from the project files.
"""
import argparse
import collections
import datetime
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pbi_model as pm  # noqa: E402
import check_pbip  # noqa: E402
import gen_docs  # noqa: E402

TODO = "TODO(onboard)"
TOOLKIT_DOCS = os.path.join(os.path.dirname(HERE), "docs")
SKELETON = os.path.join(HERE, "skeleton")
REQUIRED = ["DATA_MODEL.md", "MEASURES.md", "PAGES.md", "LAYOUT.md", "TMDL_RULES.md"]
COPIED = ["LAYOUT.md", "TMDL_RULES.md"]
FACTS = "ONBOARDING_FACTS.md"


def docs_dir(project):
    return os.path.join(project["root"], "docs")


# --------------------------------------------------------------------------- status

def status(project):
    reasons = []
    d = docs_dir(project)
    cfg_path = pm.config_path(project)
    cfg = {}
    if not os.path.isfile(cfg_path):
        reasons.append("docs/%s is missing: the agents have never analysed this project" % pm.CONFIG_NAME)
    else:
        try:
            cfg = pm.load_json(cfg_path)
        except ValueError:
            reasons.append("docs/%s is not valid JSON" % pm.CONFIG_NAME)
        if cfg.get("pbip") != os.path.basename(project["pbip"]):
            reasons.append("docs/%s was written for another project (%s)" % (pm.CONFIG_NAME, cfg.get("pbip")))
        if not cfg.get("onboarded"):
            reasons.append("onboarding was started but not finished")
    for name in REQUIRED:
        if not os.path.isfile(os.path.join(d, name)):
            reasons.append("docs/%s is missing" % name)
    todos = find_todos(project)
    if todos:
        reasons.append("%d unfinished %s mark(s): %s" % (sum(n for _f, n in todos), TODO,
                                                         ", ".join("%s (%d)" % (f, n) for f, n in todos)))
    return {"onboarded": not reasons, "project": project["root"], "pbip": os.path.basename(project["pbip"]),
            "report_format": project["report_format"], "reasons": reasons}


def find_todos(project):
    d = docs_dir(project)
    out = []
    if not os.path.isdir(d):
        return out
    for name in sorted(os.listdir(d)):
        path = os.path.join(d, name)
        if os.path.isfile(path) and name.lower().endswith((".md", ".json", ".html")) and name != FACTS:
            n = pm.read_text(path).count(TODO)
            if n:
                out.append((name, n))
    readme = os.path.join(d, "templates", "README.md")
    if os.path.isfile(readme) and TODO in pm.read_text(readme):
        out.append(("templates/README.md", pm.read_text(readme).count(TODO)))
    return out


# --------------------------------------------------------------------------- conventions

def detect_conventions(project, model, report):
    counts = collections.Counter()
    for t in model["tables"]:
        counts[t["name"]] = len(t["measures"])
    total = sum(counts.values())
    measure_table = None
    if total:
        name, n = counts.most_common(1)[0]
        table = next(t for t in model["tables"] if t["name"] == name)
        visible = [c for c in table["columns"] if not c["hidden"]]
        if n >= 0.6 * total and len(visible) <= 1:
            measure_table = name
    numbered = False
    if measure_table:
        table = next(t for t in model["tables"] if t["name"] == measure_table)
        folders = [m["props"].get("displayFolder", "") for m in table["measures"]]
        numbered = bool(folders) and all(check_pbip.FOLDER_OK.match(f) for f in folders)
    hidden = {m["props"].get("displayFolder", "") for t in model["tables"] for m in t["measures"] if m["hidden"]}
    shown = {m["props"].get("displayFolder", "") for t in model["tables"] for m in t["measures"] if not m["hidden"]}
    helper = None
    if len(hidden) == 1 and "" not in hidden and not (hidden & shown):
        helper = next(iter(hidden))
    sizes = collections.Counter()
    for p in report["pages"]:
        pj = p["json"] or {}
        if pj.get("width") and pj.get("height"):
            sizes[(int(pj["width"]), int(pj["height"]))] += 1
    width, height = sizes.most_common(1)[0][0] if sizes else pm.BASE_PAGE
    return {"measure_table": measure_table, "numbered_folders": numbered, "helper_folder": helper,
            "page": {"width": width, "height": height}, "grid": pm.scaled_grid(width, height)}


# --------------------------------------------------------------------------- facts

def _sources(expr, names):
    expr = expr or ""
    found = []
    for m in re.finditer(r'Name\s*=\s*"([^"]+)"\s*,\s*Kind\s*=\s*"Table"', expr):
        found.append("table %s" % m.group(1))
    for m in re.finditer(r'dsn=([^";]+)', expr, re.I):
        found.append("ODBC DSN %s" % m.group(1))
    for m in re.finditer(r'(Sql\.Database|Odbc\.DataSource|Odbc\.Query|Excel\.Workbook|Csv\.Document|File\.Contents|'
                         r'Web\.Contents|SharePoint\.\w+|OData\.Feed|MySQL\.Database|PostgreSQL\.Database|Folder\.Files)', expr):
        found.append(m.group(1))
    for m in re.finditer(r"\bFROM\s+([`\w.\[\]]+)", expr, re.I):
        found.append("SQL FROM %s" % m.group(1).strip("`"))
    for m in re.finditer(r'#"([^"]+)"', expr):
        if m.group(1) in names:
            found.append("query %s" % m.group(1))
    out = []
    for f in found:
        if f not in out:
            out.append(f)
    return out


def saved_selections(node, aliases=None):
    """Yield (Table[Column], literal) for every value saved in a slicer selection or a filter of a visual."""
    if isinstance(node, dict):
        if isinstance(node.get("From"), list):
            aliases = {f.get("Name"): f.get("Entity") for f in node["From"] if isinstance(f, dict)}
        cond = node.get("In") if isinstance(node.get("In"), dict) else None
        if cond and isinstance(cond.get("Expressions"), list) and isinstance(cond.get("Values"), list):
            fields = [pm.field_of(e, aliases) for e in cond["Expressions"]]
            for row in cond["Values"]:
                for f, cell in zip(fields, row if isinstance(row, list) else []):
                    value = (cell.get("Literal") or {}).get("Value") if isinstance(cell, dict) else None
                    if f and f.get("table") and value is not None:
                        yield "%s[%s]" % (f["table"], f["name"]), str(value)
        for v in node.values():
            for item in saved_selections(v, aliases):
                yield item
    elif isinstance(node, list):
        for v in node:
            for item in saved_selections(v, aliases):
                yield item


def facts(project, cfg=None):
    model = pm.load_model(project["model_dir"])
    report = pm.load_report(project["report_dir"])
    conv = detect_conventions(project, model, report)
    names = {t["name"] for t in model["tables"]} | {e["name"] for e in model["expressions"]}
    L = []
    add = L.append
    add("# Onboarding facts")
    add("")
    add("Measured by `tools/onboard_pbip.py` on %s. This is raw material for the deep analysis: it says what is in the "
        "files, not what it means. Safe to delete once the project is onboarded." % datetime.date.today().isoformat())
    add("")
    add("## Project")
    add("")
    add("- Project file: `%s`" % os.path.basename(project["pbip"]))
    add("- Model: `%s` (TMDL)" % pm.rel(project, project["model_dir"]))
    add("- Report: `%s` - format **%s**" % (pm.rel(project, project["report_dir"]), project["report_format"]))
    if project["report_format"] != "pbir":
        add("- **The report is in the older single-file format.** The agents can document and change the model, but "
            "cannot read, check or build pages until the report is saved in the PBIR format (Power BI Desktop: "
            "Options > Preview features > PBIR, then save).")
    add("- Tables: %d, columns: %d, measures: %d, relationships: %d, queries in expressions.tmdl: %d"
        % (len(model["tables"]), sum(len(t["columns"]) for t in model["tables"]),
           sum(len(t["measures"]) for t in model["tables"]), len(model["relationships"]), len(model["expressions"])))
    add("")
    add("## Conventions detected")
    add("")
    add("- Dedicated measure table: %s" % (("`%s`" % conv["measure_table"]) if conv["measure_table"]
                                          else "none (measures are spread over the tables)"))
    add("- Numbered display folders (`01 Name`): %s" % ("yes" if conv["numbered_folders"] else "no"))
    add("- Folder that holds the hidden helper measures: %s" % (("`%s`" % conv["helper_folder"]) if conv["helper_folder"] else "none"))
    add("- Page size: %d x %d" % (conv["page"]["width"], conv["page"]["height"]))
    prefixes = collections.Counter(t["name"].split(" ")[0].split("_")[0] for t in model["tables"])
    add("- First word of table names: %s" % ", ".join("%s (%d)" % kv for kv in prefixes.most_common(8)))
    add("")

    rel_of = collections.defaultdict(list)
    for r in model["relationships"]:
        arrow = "<->" if r["both"] else "->"
        note = "" if r["active"] else " (inactive)"
        rel_of[r["from_table"]].append("%s %s %s[%s]%s" % (r["from_column"], arrow, r["to_table"], r["to_column"], note))
        rel_of[r["to_table"]].append("%s <- %s[%s]%s" % (r["to_column"], r["from_table"], r["from_column"], note))
    add("## Tables")
    add("")
    add("| Table | Source kind | Columns (hidden) | Measures | Described | Related to | Source hints (verify in the file) |")
    add("|---|---|---|---|---|---|---|")
    for t in sorted(model["tables"], key=lambda t: t["name"].lower()):
        part = t["partitions"][0] if t["partitions"] else {}
        kind = {"m": "Power Query", "calculated": "DAX"}.get(part.get("partition_kind", ""), part.get("partition_kind", "?"))
        hidden = sum(1 for c in t["columns"] if c["hidden"])
        add("| %s | %s | %d (%d) | %d | %s | %s | %s |" % (
            t["name"], kind, len(t["columns"]), hidden, len(t["measures"]), "yes" if t["description"] else "no",
            ", ".join(sorted({r["to_table"] for r in model["relationships"] if r["from_table"] == t["name"]}
                             | {r["from_table"] for r in model["relationships"] if r["to_table"] == t["name"]})) or "**nothing**",
            "; ".join(_sources(part.get("expression"), names)[:6])))
    add("")
    add("## Relationships")
    add("")
    for r in model["relationships"]:
        add("- %s[%s] -> %s[%s] (%s-to-%s)%s%s" % (r["from_table"], r["from_column"], r["to_table"], r["to_column"],
                                                 r["from_cardinality"], r["to_cardinality"],
                                                 " - **both directions**" if r["both"] else "", "" if r["active"] else " - **inactive**"))
    if not model["relationships"]:
        add("- none")
    add("")

    by_col = collections.defaultdict(list)
    for t in model["tables"]:
        for c in t["columns"]:
            by_col[c["name"].lower()].append(t["name"])
    dup = {k: v for k, v in by_col.items() if len(v) > 1}
    add("## Columns with the same name in several tables")
    add("")
    add("Each one is a possible ambiguity (\"which customer?\") to settle in DATA_MODEL.md.")
    add("")
    for k in sorted(dup, key=lambda k: (-len(dup[k]), k)):
        add("- `%s`: %s" % (k, ", ".join(dup[k])))
    if not dup:
        add("- none")
    add("")
    add("## Columns that look like dates, periods or keys")
    add("")
    pat = re.compile(r"date|year|month|week|quarter|period|ann[eé]e|mois|jour|semaine|trimestre|\bid\b|_id$|code|key", re.I)
    for t in sorted(model["tables"], key=lambda t: t["name"].lower()):
        hits = ["%s (%s%s)" % (c["name"], c["props"].get("dataType", "calculated"), ", hidden" if c["hidden"] else "")
                for c in t["columns"] if pat.search(c["name"])]
        if hits:
            add("- **%s**: %s" % (t["name"], ", ".join(hits)))
    add("")

    measures = [(t["name"], m) for t in model["tables"] for m in t["measures"]]
    used_in_visuals = collections.Counter()
    slicer_fields = collections.Counter()
    for p in report["pages"]:
        for v in p["visuals"]:
            if not v["json"]:
                continue
            vtype = pm.visual_type(v["json"]) or ""
            for f in pm.projections(v["json"]):
                if f["kind"] == "measure":
                    used_in_visuals[f["name"]] += 1
                elif "licer" in vtype or "ilter" in vtype:
                    slicer_fields["%s[%s]" % (f["table"], f["name"])] += 1
    saved = collections.defaultdict(set)
    for p in report["pages"]:
        for v in p["visuals"]:
            for field, value in saved_selections(v["json"] or {}):
                saved[field].add(value)
    all_dax = "\n".join(m["expression"] or "" for _t, m in measures)
    add("## Measures")
    add("")
    per = collections.Counter((t, m["props"].get("displayFolder", "(no folder)")) for t, m in measures)
    add("| Table | Display folder | Measures |")
    add("|---|---|---|")
    for (t, f), n in sorted(per.items()):
        add("| %s | %s | %d |" % (t, f, n))
    add("")
    nodesc = [m["name"] for _t, m in measures if not m["description"]]
    noformat = [m["name"] for _t, m in measures if not m["props"].get("formatString")]
    hidden = [m["name"] for _t, m in measures if m["hidden"]]
    unused = [m["name"] for _t, m in measures
              if not used_in_visuals[m["name"]] and "[%s]" % m["name"] not in all_dax.replace("measure '%s'" % m["name"], "")]

    def listing(label, items):
        add("- %s: %d%s" % (label, len(items), (" - " + ", ".join(items[:40]) + (" ..." if len(items) > 40 else "")) if items else ""))

    listing("Without description", nodesc)
    listing("Without format string", noformat)
    listing("Hidden", hidden)
    if project["report_format"] == "pbir":
        listing("Not used by any visual nor by another measure", unused)
    add("")

    add("## Report")
    add("")
    if project["report_format"] != "pbir":
        add("Not readable (older report format). Page purposes cannot be documented from the files.")
    else:
        add("| Page | Folder | Size | Visuals | By type |")
        add("|---|---|---|---|---|")
        for p in report["pages"]:
            pj = p["json"] or {}
            types = collections.Counter(gen_docs.type_label(pm.visual_type(v["json"])) for v in p["visuals"] if v["json"])
            flag = " (drill-through)" if (pj.get("pageBinding") or {}).get("type") == "Drillthrough" else ""
            add("| %s%s | %s | %sx%s | %d | %s |" % (pj.get("displayName", "?"), flag, p["folder"], pj.get("width"), pj.get("height"),
                                                    len(p["visuals"]), ", ".join("%s %d" % kv for kv in types.most_common())))
        add("")
        add("Fields users filter on (slicers), most used first: %s"
            % (", ".join("%s (%d)" % kv for kv in slicer_fields.most_common(15)) or "none"))
        add("")
        add("Measures shown most often: %s" % (", ".join("%s (%d)" % kv for kv in used_in_visuals.most_common(15)) or "none"))
        add("")
        add("Values saved in slicers and filters (real values of the columns, the data itself is not readable here):")
        add("")
        for field in sorted(saved):
            add("- `%s`: %s" % (field, ", ".join(sorted(saved[field]))[:300]))
        if not saved:
            add("- none")
    add("")

    result = check_pbip.run(project["root"])
    add("## Offline check before any change")
    add("")
    known = [w for w in result["warnings"] if w["message"].startswith("(known before onboarding")]
    errs = collections.Counter(e["code"] for e in result["errors"] + known)
    warns = collections.Counter(w["code"] for w in result["warnings"] if w not in known)
    add("- Errors that already exist (recorded as known issues, they will not block a run): %s"
        % (", ".join("%s %d" % kv for kv in sorted(errs.items())) or "none"))
    add("- Warnings: %s" % (", ".join("%s %d" % kv for kv in sorted(warns.items())) or "none"))
    for e in (result["errors"] + known)[:25]:
        add("  - `%s` %s | %s | %s" % (e["code"], e["file"], e["where"], e["message"][:160]))
    add("")
    add("## Files to read in full for the deep analysis")
    add("")
    files = sorted(model["tmdl_files"], key=lambda f: -os.path.getsize(f))
    for f in files:
        add("- `%s` (%d bytes)" % (pm.rel(project, f), os.path.getsize(f)))
    return "\n".join(L) + "\n", conv, result


# --------------------------------------------------------------------------- prepare

def neutral_template(text):
    blocks = {
        "overview": ('      <div class="grid2" style="margin-top:20px">\n'
                     '        <div class="panel">\n          <h3>Open and refresh</h3>\n'
                     '          <p>%s: how to open the project, what must be installed on the PC, and how to refresh.</p>\n        </div>\n'
                     '        <div class="panel">\n          <h3>Data sources</h3>\n'
                     '          <p>%s: where the data comes from and how to switch environment.</p>\n        </div>\n'
                     '        <div class="panel">\n          <h3>Naming conventions</h3>\n'
                     '          <p>%s: how tables, columns and measures are named and organised.</p>\n        </div>\n'
                     '      </div>\n' % (TODO, TODO, TODO)),
        "model-note": '      <p>%s: one paragraph on how the tables are related (directions, exceptions, tables related to nothing).</p>\n' % TODO,
        "rules": ('      <div class="grid2">\n'
                  '        <div class="panel">\n          <h3>Key business rules</h3>\n'
                  '          <p>%s: the rules a reader must know to trust the numbers.</p>\n        </div>\n'
                  '        <div class="panel">\n          <h3>When you change the project</h3>\n'
                  '          <p>%s: the conventions to keep when adding measures, tables and pages.</p>\n        </div>\n'
                  '      </div>\n' % (TODO, TODO)),
    }
    for name, body in blocks.items():
        pattern = re.compile(r"(<!-- project-block:%s -->\n)(.*?)(<!-- /project-block:%s -->)" % (name, name), re.S)
        if pattern.search(text):
            text = pattern.sub(lambda m: m.group(1) + body + m.group(3), text, count=1)
    return text


def write_new(path, text, created):
    if os.path.exists(path):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    created.append(path)
    return True


def prepare(project):
    d = docs_dir(project)
    created = []
    model = pm.load_model(project["model_dir"])
    report = pm.load_report(project["report_dir"])
    home = os.path.normcase(os.path.abspath(TOOLKIT_DOCS)) == os.path.normcase(os.path.abspath(d))
    cfg_path = pm.config_path(project)
    stem = os.path.splitext(os.path.basename(project["pbip"]))[0]
    if not os.path.isfile(cfg_path):
        conv = detect_conventions(project, model, report)
        cfg = {"pbip": os.path.basename(project["pbip"]), "onboarded": None, "title": stem, "subtitle": "",
               "title_language": "%s: language of the page and visual titles, e.g. French" % TODO,
               "measure_table": conv["measure_table"], "numbered_folders": conv["numbered_folders"],
               "helper_folder": conv["helper_folder"], "page": conv["page"], "grid": conv["grid"], "known_issues": []}
        write_new(cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", created)
        # Everything the checker calls an error today existed before the agents: record it, so that only new
        # mistakes fail a run.
        result = check_pbip.run(project["root"])
        cfg["known_issues"] = [{"code": e["code"], "file": e["file"], "where": e["where"], "message": e["message"]}
                               for e in result["errors"]]
        with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    banner = ("> %s: this file was copied from %s. Adapt every project-specific statement "
              "(table, measure and page names, data sources, the grid numbers from `py tools/pbi_query.py \"<project>\" slots`), "
              "then delete this line.\n\n")
    if not home:
        toolkit_cfg = {}
        try:
            toolkit_cfg = pm.load_json(os.path.join(TOOLKIT_DOCS, pm.CONFIG_NAME))
        except (OSError, ValueError):
            pass
        origin = ("the project \"%s\"" % os.path.splitext(toolkit_cfg["pbip"])[0] if toolkit_cfg.get("pbip")
                  else "the toolkit (generic text)")
        for name in COPIED:
            src = os.path.join(TOOLKIT_DOCS, name)
            if os.path.isfile(src):
                write_new(os.path.join(d, name), banner % (TODO, origin) + pm.read_text(src).replace("\r\n", "\n"), created)
        src = os.path.join(TOOLKIT_DOCS, "templates")
        dst = os.path.join(d, "templates")
        if os.path.isdir(src) and not os.path.exists(dst):
            shutil.copytree(src, dst)
            created.append(dst)
            readme = os.path.join(dst, "README.md")
            if os.path.isfile(readme):
                text = pm.read_text(readme).replace("\r\n", "\n")
                note = ("> %s: these templates were copied from %s. The JSON and TMDL shapes are valid; check the "
                        "measure property order against this model's measure table and the example names in "
                        "spec_example.json against this model, then delete this line.\n\n" % (TODO, origin))
                with open(readme, "w", encoding="utf-8", newline="\n") as f:
                    f.write(note + text)
    for name in ("DATA_MODEL.md", "MEASURES.md"):
        src = os.path.join(SKELETON, name)
        if os.path.isfile(src):
            write_new(os.path.join(d, name), pm.read_text(src).replace("\r\n", "\n"), created)
    pages_md = os.path.join(d, "PAGES.md")
    if not os.path.exists(pages_md):
        rows = []
        for p in report["pages"]:
            pj = p["json"] or {}
            kind = "structured" if pm.is_structured(p["folder"]) else "legacy"
            if (pj.get("pageBinding") or {}).get("type") == "Drillthrough":
                kind += ", drill-through"
            rows.append("| %s | %s | %s | %s: what question this page answers, with which slicers |"
                        % (pj.get("displayName", p["folder"]).replace("|", "\\|"), p["folder"], kind, TODO))
        text = pm.read_text(os.path.join(SKELETON, "PAGES.md")).replace("\r\n", "\n").replace("__PAGE_ROWS__", "\n".join(rows))
        if project["report_format"] != "pbir":
            text = text.replace("__FORMAT_NOTE__", "The report is in the older single-file format: the agents cannot "
                                "read its pages. Save it in the PBIR format from Power BI Desktop, then run `/onboard` again.")
        else:
            text = text.replace("__FORMAT_NOTE__\n\n", "")
        write_new(pages_md, text, created)
    write_new(os.path.join(d, "CHANGELOG.md"), pm.read_text(os.path.join(SKELETON, "CHANGELOG.md")).replace("\r\n", "\n"), created)
    if not home:
        write_new(os.path.join(d, "doc_template.html"), neutral_template(pm.read_text(gen_docs.TEMPLATE)), created)
    text, _conv, result = facts(project)
    with open(os.path.join(d, FACTS), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return created, result


def finish(project):
    st = status(project)
    blocking = [r for r in st["reasons"] if "not finished" not in r]
    if blocking:
        return False, blocking
    cfg = pm.load_json(pm.config_path(project))
    cfg["onboarded"] = datetime.date.today().isoformat()
    with open(pm.config_path(project), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return True, []


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="First-time setup of a Power BI project for the agents.")
    ap.add_argument("project")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--facts", action="store_true")
    ap.add_argument("--finish", action="store_true")
    args = ap.parse_args()
    try:
        project = pm.find_project(args.project)
        if args.status:
            st = status(project)
            print(json.dumps(st, ensure_ascii=False, indent=1))
            return 0   # informational: "not onboarded" is an answer, not an error
        if args.facts:
            print(facts(project)[0])
            return 0
        if args.finish:
            ok, reasons = finish(project)
            print(json.dumps({"onboarded": ok, "reasons": reasons}, ensure_ascii=False, indent=1))
            return 0 if ok else 1
        created, result = prepare(project)
        subprocess_note = gen_docs_run(project)
        print(json.dumps({"prepared": True, "project": project["root"], "report_format": project["report_format"],
                          "created": [pm.rel(project, p) for p in created],
                          "facts": pm.rel(project, os.path.join(docs_dir(project), FACTS)),
                          "todo": dict(find_todos(project)), "gen_docs": subprocess_note,
                          "check": {"errors": len(result["errors"]), "warnings": len(result["warnings"])}},
                         ensure_ascii=False, indent=1))
        return 0
    except pm.ProjectError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2


def gen_docs_run(project):
    """Fill the generated catalogues of the fresh skeletons."""
    import subprocess
    p = subprocess.run([sys.executable, os.path.join(HERE, "gen_docs.py"), project["root"]],
                       capture_output=True, text=True, encoding="utf-8")
    return (p.stdout or p.stderr).strip().splitlines()[-2:]


if __name__ == "__main__":
    sys.exit(main())
