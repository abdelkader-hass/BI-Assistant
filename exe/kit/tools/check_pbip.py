"""Offline verifier for the Power BI project (TMDL model + PBIR report).

    py tools/check_pbip.py "<project folder>" [--json] [--baseline "<backup folder>"]
                           [--fix-eol] [--allow-page <page folder>] [--positions <page>] [--grid]

Project conventions (measure table, folders, page grid, issues known before onboarding) come from
docs/pbi_project.json, written by tools/onboard_pbip.py.

Exit code 0 = no error (warnings allowed), 1 = at least one error, 2 = not a project.
It cannot replace Power BI Desktop (no DAX engine here): it catches the mistakes that
make Desktop refuse the files or show broken visuals. See docs/WORKFLOW.md.
"""
import argparse
import filecmp
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbi_model as pm  # noqa: E402

GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
NAME_OK = re.compile(r"^[\w-]{1,50}$")
PAGE_NAME_20 = re.compile(r"^[A-Za-z0-9]{20}$")
FOLDER_OK = re.compile(r"^\d\d \S.*$")
Z_BANDS = {"slicer": (9000, 9999), "card": (6000, 6999), "content": (2000, 5999)}
TOL = 1.0  # pixels


class Issues:
    def __init__(self, project):
        self.project = project
        self.items = []

    def add(self, level, code, path, where, message):
        self.items.append({"level": level, "code": code,
                           "file": pm.rel(self.project, path) if path else "",
                           "where": where or "", "message": message})

    def error(self, code, path, where, message):
        self.add("error", code, path, where, message)

    def warn(self, code, path, where, message):
        self.add("warning", code, path, where, message)


# --------------------------------------------------------------------------- text format

def _to_crlf(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def report_json_files(project):
    out = [os.path.join(project["report_dir"], "definition.pbir")]
    d = os.path.join(project["report_dir"], "definition")
    for base, _dirs, files in os.walk(d):
        for n in sorted(files):
            if n.lower().endswith(".json"):
                out.append(os.path.join(base, n))
    return out


def check_text_format(project, model, issues, fix):
    """Encoding, line endings and indentation. With fix=True the files are normalised first."""
    fixed = []
    for path in model["tmdl_files"]:
        data = pm.read_bytes(path)
        try:
            text = data[3:].decode("utf-8") if data[:3] == b"\xef\xbb\xbf" else data.decode("utf-8")
        except UnicodeDecodeError as e:
            issues.error("TMDL_ENCODING", path, "", "not valid UTF-8: %s" % e)
            continue
        if fix:
            # Minimal repair: line endings, BOM, final newline. A compliant file is never rewritten.
            wanted = _to_crlf(text)
            if wanted and not wanted.endswith("\r\n"):
                wanted += "\r\n"
            wanted = wanted.encode("utf-8")
            if wanted != data:
                with open(path, "wb") as f:
                    f.write(wanted)
                fixed.append(pm.rel(project, path))
                data = wanted
        if data[:3] == b"\xef\xbb\xbf":
            issues.error("TMDL_ENCODING", path, "", "file starts with a UTF-8 BOM; save it as UTF-8 without BOM")
        if data.count(b"\n") != data.count(b"\r\n"):
            issues.error("TMDL_EOL", path, "", "line endings must be CRLF (run the checker with --fix-eol)")
        if data and not data.endswith(b"\n"):
            issues.warn("TMDL_EOL", path, "", "file should end with a newline")
        bad = 0
        for n, line in enumerate(pm.split_lines(text), 1):
            lead = re.match(r"[ \t]*", line).group(0)
            if not line.strip() or " " not in lead:
                continue
            tabs = len(lead) - len(lead.lstrip("\t"))
            if lead[0] == " " or "\t" in lead.lstrip("\t") or tabs < 2:
                bad += 1
                if bad <= 5:
                    issues.error("TMDL_INDENT", path, "line %d" % n,
                                 "indentation must be TAB characters (spaces are only allowed after the tabs, "
                                 "inside a DAX / M expression body)")
        if bad > 5:
            issues.error("TMDL_INDENT", path, "", "%d more lines with space indentation" % (bad - 5))
    for path in report_json_files(project):
        if not os.path.isfile(path):
            continue
        data = pm.read_bytes(path)
        if fix:
            try:
                text = data[3:].decode("utf-8") if data[:3] == b"\xef\xbb\xbf" else data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                wanted = _to_crlf(text).encode("utf-8")
                if wanted != data:
                    with open(path, "wb") as f:
                        f.write(wanted)
                    fixed.append(pm.rel(project, path))
                    data = wanted
        if data[:3] == b"\xef\xbb\xbf":
            issues.error("JSON_ENCODING", path, "", "file starts with a UTF-8 BOM; save it as UTF-8 without BOM")
        if data.count(b"\n") != data.count(b"\r\n"):
            issues.warn("JSON_EOL", path, "", "line endings should be CRLF (run the checker with --fix-eol)")
    return fixed


# --------------------------------------------------------------------------- DAX references

_scan_dax = pm.strip_dax   # shared with pbi_query / pbi_write / gen_docs


# Quoted table names are matched in one left-to-right pass so that quotes pair up correctly.
_RE_QUOTED = re.compile(r"'((?:[^']|'')+)'(?:\s*\[([^\]]+)\])?")
_RE_BTABLE_COL = re.compile(r"(?<![\w'\]])([A-Za-z_]\w*)\[([^\]]+)\]")
_RE_BARE = re.compile(r"(?<![\w'\]])\[([^\]]+)\]")


def check_dax(expr, idx, all_columns):
    """Return a list of messages for references that do not resolve in the model."""
    code, strings = _scan_dax(expr or "")
    problems = []
    virtual = set(strings)

    def qualified(table, name):
        if table not in idx["tables"]:
            return "table '%s' does not exist" % table
        if (table, name) in idx["columns"] or idx["measures"].get(name) == table:
            return None
        return "'%s'[%s] does not exist (no such column or measure in that table)" % (table, name)

    for m in _RE_QUOTED.finditer(code):
        table = m.group(1).replace("''", "'")
        if m.group(2) is not None:
            msg = qualified(table, m.group(2))
            if msg:
                problems.append(msg)
        elif table not in idx["tables"]:
            problems.append("table '%s' does not exist" % table)
    # Blank the quoted names so the next patterns only see unquoted references.
    code = _RE_QUOTED.sub(lambda q: " " * len(q.group(0)), code)
    for m in _RE_BTABLE_COL.finditer(code):
        if m.group(1) in idx["tables"]:
            msg = qualified(m.group(1), m.group(2))
            if msg:
                problems.append(msg)
        elif not m.group(1).startswith("_"):
            problems.append("%s[%s]: table '%s' does not exist" % (m.group(1), m.group(2), m.group(1)))
    for m in _RE_BARE.finditer(code):
        name = m.group(1)
        if name in idx["measures"] or name in all_columns or name in virtual:
            continue
        problems.append("[%s] is not a measure or column of the model" % name)
    return sorted(set(problems))


# --------------------------------------------------------------------------- model checks

def check_model(project, model, issues, cfg):
    for path, msg in model["problems"]:
        issues.error("TMDL_PARSE", path, "", msg)
    idx = pm.model_index(model)
    all_columns = {c for _t, c in idx["columns"]}
    model_file = os.path.join(model["dir"], "model.tmdl")

    names = {}
    for t in model["tables"]:
        names.setdefault(t["name"], []).append(t["file"])
        stem = os.path.splitext(os.path.basename(t["file"]))[0]
        if stem != t["name"]:
            issues.warn("TABLE_FILE", t["file"], t["name"], "file name should be '%s.tmdl'" % t["name"])
        if not t["partitions"]:
            issues.error("TABLE_PARTITION", t["file"], t["name"], "table has no partition (no data source)")
        if t["name"] not in model["ref_tables"]:
            issues.error("MODEL_REF", model_file, t["name"],
                         "model.tmdl has no line \"ref table %s\"" % _q(t["name"]))
        for p in t["partitions"]:
            if p.get("partition_kind") == "m" and t["name"] not in model["query_order"]:
                issues.warn("QUERY_ORDER", model_file, t["name"],
                            "Power Query table is missing from annotation PBI_QueryOrder")
        seen = {}
        for c in t["columns"]:
            where = "%s[%s]" % (t["name"], c["name"])
            if c["name"] in seen:
                issues.error("COLUMN_DUP", t["file"], where, "column declared twice (line %d and %d)" % (seen[c["name"]], c["line"]))
            seen[c["name"]] = c["line"]
            calculated = c["expression"] is not None
            inferred = bool(c["props"].get("isNameInferred"))  # column of a DAX table: Desktop writes few properties
            for prop in (() if inferred else ("summarizeBy",) + (() if calculated else ("sourceColumn",))):
                if prop not in c["props"]:
                    issues.warn("COLUMN_PROPS", t["file"], where, "column has no %s" % prop)
            if not inferred and "SummarizationSetBy" not in c["annotations"]:
                issues.warn("COLUMN_PROPS", t["file"], where, "column has no annotation SummarizationSetBy")
            sort_by = c["props"].get("sortByColumn")
            if sort_by and (t["name"], pm.unquote(sort_by)) not in idx["columns"]:
                issues.error("COLUMN_SORT", t["file"], where, "sortByColumn %s does not exist" % sort_by)
            if calculated:
                for msg in check_dax(c["expression"], idx, all_columns):
                    issues.error("DAX_REF", t["file"], where, msg)
    for name, files in names.items():
        if len(files) > 1:
            issues.error("TABLE_DUP", files[1], name, "table declared in %d files" % len(files))
    for name in model["ref_tables"]:
        if name not in idx["tables"]:
            issues.error("MODEL_REF", model_file, name, "\"ref table\" points to a table that has no file in tables/")

    # lineage tags
    tags = {}
    for t in model["tables"]:
        objs = [(t["name"], t)] + [("%s[%s]" % (t["name"], o["name"]), o) for o in t["columns"] + t["measures"]]
        for where, o in objs:
            _lineage(issues, tags, t["file"], where, o["props"].get("lineageTag"))
    for e in model["expressions"]:
        _lineage(issues, tags, e["file"], "expression " + e["name"], e["props"].get("lineageTag"))

    # measures
    seen = {}
    for t in model["tables"]:
        col_names = {c["name"] for c in t["columns"]}
        for m in t["measures"]:
            where = "[%s]" % m["name"]
            if m["name"] in seen:
                issues.error("MEASURE_DUP", t["file"], where, "measure name already used (%s line %d)"
                             % (os.path.basename(seen[m["name"]][0]), seen[m["name"]][1]))
            seen[m["name"]] = (t["file"], m["line"])
            if m["name"] in col_names:
                issues.error("MEASURE_DUP", t["file"], where, "a column of the same table has the same name")
            if not (m["expression"] or "").strip():
                issues.error("MEASURE_EMPTY", t["file"], where, "measure has no DAX expression")
            folder = m["props"].get("displayFolder", "")
            home, helper = cfg.get("measure_table"), cfg.get("helper_folder")
            if home and t["name"] != home:
                issues.warn("MEASURE_HOME", t["file"], where, "measures belong in the %s table" % home)
            elif home and cfg.get("numbered_folders") and not FOLDER_OK.match(folder):
                issues.error("MEASURE_FOLDER", t["file"], where,
                             "displayFolder must be a numbered folder such as \"05 Contracts\" (found \"%s\")" % folder)
            if helper and (folder == helper) != m["hidden"]:
                issues.error("MEASURE_HELPER", t["file"], where,
                             "measures in \"%s\" must be hidden, and hidden measures must be in that folder" % helper)
            if not m["description"]:
                issues.warn("MEASURE_DESC", t["file"], where, "measure has no /// description")
            for msg in check_dax(m["expression"], idx, all_columns):
                issues.error("DAX_REF", t["file"], where, msg)

    # relationships
    seen = {}
    for r in model["relationships"]:
        where = "relationship " + r["name"]
        if r["name"] in seen:
            issues.error("RELATIONSHIP_DUP", r["file"], where, "relationship name used twice")
        seen[r["name"]] = True
        for side in ("from", "to"):
            t, c = r[side + "_table"], r[side + "_column"]
            if t is None or (t, c) not in idx["columns"]:
                issues.error("RELATIONSHIP_REF", r["file"], where,
                             "%sColumn %s[%s] does not exist" % (side, t, c))
    return idx


def _q(name):
    return name if re.match(r"^\w+$", name) else "'%s'" % name.replace("'", "''")


def _lineage(issues, tags, path, where, tag):
    if not tag:
        issues.error("LINEAGE_TAG", path, where, "missing lineageTag (get one with: py tools/new_ids.py guid)")
    elif not GUID.match(tag):
        issues.error("LINEAGE_TAG", path, where, "lineageTag \"%s\" is not a GUID" % tag)
    elif tag.lower() in tags:
        issues.error("LINEAGE_TAG", path, where, "lineageTag %s already used by %s" % (tag, tags[tag.lower()]))
    else:
        tags[tag.lower()] = where


# --------------------------------------------------------------------------- report checks

def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _band(vtype):
    t = (vtype or "").lower()
    if "slicer" in t or "filter" in t:
        return "slicer"
    if t in ("card", "multirowcard", "kpi", "cardvisual"):
        return "card"
    return "content"


def check_report(project, report, idx, issues, allow_pages, cfg):
    stats = {"pages": 0, "visuals": 0, "field_refs": 0}
    if report.get("format") == "legacy":
        issues.warn("REPORT_FORMAT", os.path.join(project["report_dir"], "definition", "report.json"), "",
                    "the report is in the older single-file format: pages and visuals cannot be checked or built. "
                    "In Power BI Desktop enable the PBIR report format (Options > Preview features), then save.")
        return stats
    if report["error"]:
        issues.error("PAGES_JSON", report["pages_file"], "", "cannot read pages.json: %s" % report["error"])
    folders = [p["folder"] for p in report["pages"]]
    order = report["pageOrder"]
    for name in order:
        if name not in folders:
            issues.error("PAGES_ORDER", report["pages_file"], name, "pageOrder lists a page that has no folder")
    for name in folders:
        if name not in order:
            issues.error("PAGES_ORDER", report["pages_file"], name, "page folder is missing from pageOrder")
    if len(set(order)) != len(order):
        issues.error("PAGES_ORDER", report["pages_file"], "", "pageOrder contains a page twice")
    if report["activePageName"] and report["activePageName"] not in folders:
        issues.error("PAGES_ORDER", report["pages_file"], report["activePageName"], "activePageName is not an existing page")

    display_names, bindings, visual_names = {}, {}, {}
    for page in report["pages"]:
        stats["pages"] += 1
        folder, pj = page["folder"], page["json"]
        structured = pm.is_structured(folder)
        strict = structured  # legacy pages keep their hand-made layout: layout issues stay warnings
        if page["error"]:
            issues.error("JSON_PARSE", page["file"], folder, "page.json is not valid JSON: %s" % page["error"])
            continue
        where = "page %s" % folder
        if pj.get("name") != folder:
            issues.error("PAGE_NAME", page["file"], where, "\"name\" (%s) must equal the folder name" % pj.get("name"))
        if not NAME_OK.match(folder):
            issues.error("PAGE_NAME", page["file"], where, "page name may only contain letters, digits, _ and -")
        elif structured and not PAGE_NAME_20.match(folder):
            issues.error("PAGE_NAME", page["file"], where,
                         "structured page names are exactly 20 letters/digits (use: py tools/new_ids.py page <slug>)")
        dn = pj.get("displayName")
        if not dn:
            issues.error("PAGE_SCHEMA", page["file"], where, "displayName is missing")
        elif dn in display_names:
            issues.warn("PAGE_SCHEMA", page["file"], where, "displayName \"%s\" is also used by page %s" % (dn, display_names[dn]))
        else:
            display_names[dn] = folder
        pw, ph = pj.get("width"), pj.get("height")
        if not (_num(pw) and _num(ph)):
            issues.error("PAGE_SCHEMA", page["file"], where, "width / height are missing")
            pw, ph = cfg["page"]["width"], cfg["page"]["height"]
        if "$schema" not in pj:
            issues.error("PAGE_SCHEMA", page["file"], where, "\"$schema\" is missing")
        b = (pj.get("pageBinding") or {}).get("name")
        if b:
            if b in bindings:
                issues.error("PAGE_BINDING", page["file"], where, "pageBinding.name already used by page %s" % bindings[b])
            bindings[b] = folder
            if not NAME_OK.match(b):
                issues.error("PAGE_BINDING", page["file"], where, "pageBinding.name may only contain letters, digits, _ and -")
        _check_refs(issues, idx, page["file"], where, pj, stats)

        rects = []
        zs = {}
        for vis in page["visuals"]:
            stats["visuals"] += 1
            vf, vj = vis["folder"], vis["json"]
            vwhere = "%s / %s" % (dn or folder, vf)
            if vis["error"]:
                issues.error("JSON_PARSE", vis["file"], vwhere, "visual.json is not valid JSON: %s" % vis["error"])
                continue
            if vj.get("name") != vf:
                issues.error("VISUAL_NAME", vis["file"], vwhere, "\"name\" (%s) must equal the folder name" % vj.get("name"))
            if not NAME_OK.match(vf):
                issues.error("VISUAL_NAME", vis["file"], vwhere, "visual name may only contain letters, digits, _ and - (max 50)")
            if vf in visual_names and visual_names[vf] != folder:
                issues.warn("VISUAL_NAME", vis["file"], vwhere, "visual name also used on page %s" % visual_names[vf])
            visual_names[vf] = folder
            if "$schema" not in vj:
                issues.error("VISUAL_SCHEMA", vis["file"], vwhere, "\"$schema\" is missing")
            vtype = pm.visual_type(vj)
            if not vtype:
                issues.error("VISUAL_SCHEMA", vis["file"], vwhere, "visual.visualType is missing")
            pos = pm.position(vj)
            if not all(_num(pos[k]) for k in ("x", "y", "width", "height")):
                issues.error("VISUAL_POSITION", vis["file"], vwhere, "position needs numeric x, y, width, height")
                continue
            lvl = issues.error if strict else issues.warn
            if not (_num(pos["z"]) and _num(pos["tabOrder"])):
                lvl("VISUAL_POSITION", vis["file"], vwhere, "position needs numeric z and tabOrder")
            elif structured:
                if pos["z"] != pos["tabOrder"]:
                    issues.warn("Z_ORDER", vis["file"], vwhere, "z (%s) and tabOrder (%s) should be equal" % (pos["z"], pos["tabOrder"]))
                lo, hi = Z_BANDS[_band(vtype)]
                if not lo <= pos["z"] <= hi:
                    issues.warn("Z_ORDER", vis["file"], vwhere, "z %s is outside the %s band %d-%d" % (pos["z"], _band(vtype), lo, hi))
                if pos["z"] in zs:
                    issues.warn("Z_ORDER", vis["file"], vwhere, "same z as %s" % zs[pos["z"]])
                zs[pos["z"]] = vf
            x, y, w, h = pos["x"], pos["y"], pos["width"], pos["height"]
            if x < -TOL or y < -TOL or x + w > pw + TOL or y + h > ph + TOL or w <= 0 or h <= 0:
                lvl("VISUAL_BOUNDS", vis["file"], vwhere,
                    "visual (x=%g y=%g w=%g h=%g) is outside the %gx%g page" % (x, y, w, h, pw, ph))
            if vtype != "visualGroup":
                rects.append((vf, x, y, w, h, vis["file"], vwhere, vtype))
            if structured:
                _check_grid(issues, vis["file"], vwhere, vtype, x, y, w, h, vj, cfg["grid"])
            _check_refs(issues, idx, vis["file"], vwhere, vj, stats)
            _check_projections(issues, vis["file"], vwhere, vj)
        overlaps = []
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, c = rects[i], rects[j]
                ox = min(a[1] + a[3], c[1] + c[3]) - max(a[1], c[1])
                oy = min(a[2] + a[4], c[2] + c[4]) - max(a[2], c[2])
                if ox > TOL and oy > TOL:
                    overlaps.append((a, c, ox, oy))
        if strict:
            for a, c, ox, oy in overlaps:
                issues.error("VISUAL_OVERLAP", a[5], a[6], "overlaps %s by %gx%g px" % (c[0], round(ox, 1), round(oy, 1)))
        elif overlaps:
            issues.warn("VISUAL_OVERLAP", page["file"], where,
                        "legacy page with %d overlapping visual pairs (left as is): %s"
                        % (len(overlaps), ", ".join("%s/%s" % (a[0], c[0]) for a, c, _x, _y in overlaps[:4])))
        if structured:
            _check_reading_order(issues, page, dn or folder)
    return stats


def _check_grid(issues, path, where, vtype, x, y, w, h, vj, g):
    band = _band(vtype)
    SLICER_Y, SLICER_H, CARD_Y, CARD_H = g["slicer_y"], g["slicer_h"], g["card_y"], g["card_h"]
    CONTENT_TOP, CONTENT_LEFT, CONTENT_RIGHT = g["content_top"], g["content_left"], g["content_right"]
    if any(abs(v - round(v)) > 0.001 for v in (x, y, w, h)):
        issues.warn("GRID", path, where, "position is not on whole pixels (x=%g y=%g w=%g h=%g)" % (x, y, w, h))
    if band == "slicer" and (abs(y - SLICER_Y) > TOL or abs(h - SLICER_H) > TOL):
        issues.warn("GRID", path, where, "slicers sit in the top row: y=%d, height=%d (found y=%g h=%g)" % (SLICER_Y, SLICER_H, y, h))
    if band == "card" and (abs(y - CARD_Y) > TOL or abs(h - CARD_H) > TOL):
        issues.warn("GRID", path, where, "KPI cards sit at y=%d, height=%d (found y=%g h=%g)" % (CARD_Y, CARD_H, y, h))
    if band == "content" and (y < CONTENT_TOP - TOL or x < CONTENT_LEFT - TOL or x + w > CONTENT_RIGHT + TOL):
        issues.warn("GRID", path, where, "charts and tables start at y>=%d and stay between x=%d and x=%d"
                    % (CONTENT_TOP, CONTENT_LEFT, CONTENT_RIGHT))
    if band != "slicer" and not pm.visual_title(vj):
        issues.warn("TITLE", path, where, "visual has no title")
    if band == "slicer" and not pm.visual_title(vj):
        issues.warn("TITLE", path, where, "slicer has no title")


def _check_reading_order(issues, page, label):
    items = []
    for vis in page["visuals"]:
        if not vis["json"]:
            continue
        pos = pm.position(vis["json"])
        if all(_num(pos[k]) for k in ("x", "y", "tabOrder")):
            items.append((_band(pm.visual_type(vis["json"])), round(pos["y"] / 20.0), pos["x"], pos["tabOrder"], vis["folder"]))
    for band in ("slicer", "card", "content"):
        group = sorted(i for i in items if i[0] == band)
        tab = [g[3] for g in group]
        if tab != sorted(tab):
            issues.warn("Z_ORDER", page["file"], "page %s" % label,
                        "%s tabOrder does not follow reading order (left to right, top to bottom): %s"
                        % (band, ", ".join(g[4] for g in group)))


def _check_refs(issues, idx, path, where, node, stats):
    for kind, table, name, jpath in pm.all_field_refs(node):
        stats["field_refs"] += 1
        label = "%s[%s]" % (table, name)
        if table is None:
            issues.warn("FIELD_REF", path, where, "cannot resolve the table alias of field \"%s\" (%s)" % (name, jpath))
        elif table not in idx["tables"]:
            issues.error("FIELD_REF", path, where, "table \"%s\" does not exist in the model (field %s)" % (table, label))
        elif kind == "column" and (table, name) not in idx["columns"]:
            hint = " - it is a measure: reference it as \"Measure\"" if idx["measures"].get(name) == table else ""
            issues.error("FIELD_REF", path, where, "column %s does not exist in the model%s" % (label, hint))
        elif kind == "measure" and idx["measures"].get(name) != table:
            if (table, name) in idx["columns"]:
                hint = " - it is a column: reference it as \"Column\""
            elif name in idx["measures"]:
                hint = " - the measure lives in table \"%s\"" % idx["measures"][name]
            else:
                hint = ""
            issues.error("FIELD_REF", path, where, "measure %s does not exist in the model%s" % (label, hint))


def _check_projections(issues, path, where, vj):
    shown = {}
    for f in pm.projections(vj):
        if f["kind"] == "param":
            continue
        base = "%s.%s" % (f["table"], f["name"])
        qr = f.get("queryRef")
        if qr is None:
            issues.error("QUERY_REF", path, where, "projection of %s has no queryRef" % base)
        elif qr != base and qr != f["name"] and not re.match(r"^\w+\(%s\)$" % re.escape(base), qr):
            issues.warn("QUERY_REF", path, where, "queryRef \"%s\" does not match the field %s" % (qr, base))
        label = f.get("label") or f.get("nativeQueryRef") or f["name"]
        key = (f["kind"], f["table"], f["name"], f["agg"])
        if label in shown and shown[label] != key:
            issues.error("DISPLAY_NAME", path, where,
                         "two different fields are shown with the same name \"%s\" (Power BI error "
                         "CouldNotResolveSemanticQueryDefinition): give one a displayName" % label)
        shown[label] = key


# --------------------------------------------------------------------------- baseline diff

PROTECTED = (".pbi", "StaticResources", "cultures")
IGNORED_DIRS = ("__pycache__", ".git", ".work")   # docs/.work holds the agents' scratch files (spec.json)


def _tree(root):
    out = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for n in files:
            full = os.path.join(base, n)
            out[os.path.relpath(full, root).replace("\\", "/")] = full
    return out


def check_baseline(project, baseline, issues, allow_pages):
    if not os.path.isdir(baseline):
        issues.error("BASELINE", "", baseline, "baseline folder not found")
        return []
    now, old = _tree(project["root"]), _tree(baseline)
    changed = []
    for relp in sorted(set(now) | set(old)):
        if relp not in old:
            changed.append({"path": relp, "change": "added"})
        elif relp not in now:
            changed.append({"path": relp, "change": "deleted"})
        elif not filecmp.cmp(now[relp], old[relp], shallow=False):
            changed.append({"path": relp, "change": "modified"})
    for c in changed:
        parts = c["path"].split("/")
        if any(p in PROTECTED for p in parts):
            issues.error("BASELINE_PROTECTED", os.path.join(project["root"], c["path"]), "",
                         "%s file in a protected folder (.pbi, StaticResources, cultures): restore it from the backup" % c["change"])
        if "pages" in parts:
            i = parts.index("pages")
            if len(parts) > i + 2:
                page = parts[i + 1]
                if not pm.is_structured(page) and page not in allow_pages:
                    issues.error("BASELINE_LEGACY", os.path.join(project["root"], c["path"]), "page " + page,
                                 "%s file in a legacy page that this run was not allowed to touch" % c["change"])
    try:
        a = pm.load_json(os.path.join(baseline, os.path.relpath(pm.load_report(project["report_dir"])["pages_file"], project["root"])))
        b = pm.load_json(pm.load_report(project["report_dir"])["pages_file"])
        if a.get("activePageName") != b.get("activePageName"):
            issues.error("BASELINE_PROTECTED", os.path.join(project["report_dir"], "definition", "pages", "pages.json"),
                         "activePageName", "activePageName must not change")
    except (OSError, ValueError):
        pass
    return changed


# --------------------------------------------------------------------------- spec check and semantic diff

def _page_prefix(folder):
    m = pm.STRUCTURED_PAGE.match(folder)
    return "d%s_" % m.group(1) if m else ""


def _strip_number(name):
    return re.sub(r"^\s*\d+\s*[·\-:.]?\s*", "", name or "").strip().lower()


def spec_check(spec, model, report, cfg, page_folder=None):
    """Is everything the analyst's spec asked for in the project? Returns the list of missing items ([] = ok)."""
    idx = pm.model_index(model)
    missing = []
    for m in spec.get("measures") or []:
        name, table = m.get("name"), m.get("table") or cfg.get("measure_table")
        if idx["measures"].get(name) != table:
            missing.append("measure [%s] is not in table %s" % (name, table))
    for t in spec.get("tables") or []:
        if (t.get("name") or "") not in idx["tables"]:
            missing.append("table \"%s\" was not added" % t.get("name"))
    page = spec.get("page") or {}
    visuals = spec.get("visuals") or []
    folder = page_folder or page.get("folder")
    target = None
    if folder:
        target = next((p for p in report["pages"] if p["folder"] == folder), None)
    elif page.get("displayName"):
        want = _strip_number(page["displayName"])
        cands = [p for p in report["pages"] if _strip_number((p["json"] or {}).get("displayName")) == want]
        target = cands[-1] if cands else None
    if visuals and not target:
        missing.append("page \"%s\" was not found in the report" % (folder or page.get("displayName")))
        return missing
    if not target:
        return missing
    prefix = _page_prefix(target["folder"])
    present = {v["folder"]: v for v in target["visuals"]}
    for v in visuals:
        vf = prefix + (v.get("name") or "")
        vis = present.get(vf)
        if not vis:
            missing.append("visual %s is not on page %s" % (vf, target["folder"]))
            continue
        if not vis["json"]:
            missing.append("visual %s is not valid JSON" % vf)
            continue
        have = {(f["kind"], f["table"], f["name"]) for f in pm.projections(vis["json"])}
        for f in v.get("fields") or []:
            key = ("measure", f.get("table"), f["measure"]) if "measure" in f else ("column", f.get("table"), f.get("column"))
            if key not in have:
                missing.append("visual %s: field %s[%s] is not bound" % (vf, key[1], key[2]))
        if v.get("title") and (pm.visual_title(vis["json"]) or "") != v["title"]:
            missing.append("visual %s: title is \"%s\", spec says \"%s\"" % (vf, pm.visual_title(vis["json"]), v["title"]))
    return missing


def _vis_fields(vj):
    return ["%s:%s" % (f["role"], "[%s]" % f["name"] if f["kind"] == "measure" else "%s[%s]" % (f["table"], f["name"]))
            for f in pm.projections(vj)]


def semantic_diff(project, baseline):
    """What changed since the backup, in business terms: one line per measure / table / page / visual."""
    try:
        old_p = pm.find_project(baseline)
    except pm.ProjectError as e:
        return ["cannot read the backup: %s" % e]
    om_, nm_ = pm.load_model(old_p["model_dir"]), pm.load_model(project["model_dir"])
    orep, nrep = pm.load_report(old_p["report_dir"]), pm.load_report(project["report_dir"])
    lines = []
    om = {m["name"]: (t["name"], m) for t in om_["tables"] for m in t["measures"]}
    nm = {m["name"]: (t["name"], m) for t in nm_["tables"] for m in t["measures"]}
    for name in nm:
        if name not in om:
            t, m = nm[name]
            lines.append("measure added: [%s] in %s, folder \"%s\"%s" % (name, t, m["props"].get("displayFolder", ""),
                                                                       " (hidden helper)" if m["hidden"] else ""))
    for name in om:
        if name not in nm:
            lines.append("measure removed: [%s]" % name)
    for name in nm:
        if name in om:
            a, b = om[name][1], nm[name][1]
            what = []
            if (a["expression"] or "").strip() != (b["expression"] or "").strip():
                what.append("DAX")
            for prop, label in (("formatString", "format"), ("displayFolder", "folder")):
                if a["props"].get(prop, "") != b["props"].get(prop, ""):
                    what.append("%s %s -> %s" % (label, a["props"].get(prop, "") or "(none)", b["props"].get(prop, "") or "(none)"))
            if a["hidden"] != b["hidden"]:
                what.append("hidden -> %s" % b["hidden"])
            if a["description"] != b["description"]:
                what.append("description")
            if what:
                lines.append("measure changed: [%s]: %s" % (name, ", ".join(what)))
    ot = {t["name"]: t for t in om_["tables"]}
    nt = {t["name"]: t for t in nm_["tables"]}
    for name in nt:
        if name not in ot:
            lines.append("table added: %s (%d columns)" % (name, len(nt[name]["columns"])))
        else:
            oc = {c["name"] for c in ot[name]["columns"]}
            nc = {c["name"] for c in nt[name]["columns"]}
            for c in sorted(nc - oc):
                lines.append("column added: %s[%s]" % (name, c))
            for c in sorted(oc - nc):
                lines.append("column removed: %s[%s]" % (name, c))
    for name in ot:
        if name not in nt:
            lines.append("table removed: %s" % name)
    orl = {r["name"] for r in om_["relationships"]}
    nrl = {r["name"] for r in nm_["relationships"]}
    for r in sorted(nrl - orl):
        lines.append("relationship added: %s" % r)
    for r in sorted(orl - nrl):
        lines.append("relationship removed: %s" % r)
    op = {p["folder"]: p for p in orep["pages"]}
    np_ = {p["folder"]: p for p in nrep["pages"]}
    for f, p in np_.items():
        dn = (p["json"] or {}).get("displayName", f)
        if f not in op:
            lines.append("page added: %s \"%s\" (%d visuals)" % (f, dn, len(p["visuals"])))
            continue
        q = op[f]
        if (q["json"] or {}).get("displayName") != dn:
            lines.append("page renamed: %s \"%s\" -> \"%s\"" % (f, (q["json"] or {}).get("displayName"), dn))
        ov = {v["folder"]: v for v in q["visuals"]}
        nv = {v["folder"]: v for v in p["visuals"]}
        for vf, v in nv.items():
            if vf not in ov:
                lines.append("visual added: %s / %s (%s \"%s\")" % (dn, vf, pm.visual_type(v["json"]), pm.visual_title(v["json"]) or ""))
                continue
            a, b = ov[vf]["json"], v["json"]
            if not a or not b:
                if a != b:
                    lines.append("visual changed: %s / %s" % (dn, vf))
                continue
            what = []
            pa, pb = pm.position(a), pm.position(b)
            if any(pa[k] != pb[k] for k in ("x", "y", "width", "height")):
                what.append("moved/resized %s -> %s" % ([pa[k] for k in ("x", "y", "width", "height")], [pb[k] for k in ("x", "y", "width", "height")]))
            if pa["z"] != pb["z"] or pa["tabOrder"] != pb["tabOrder"]:
                what.append("z/tabOrder")
            if _vis_fields(a) != _vis_fields(b):
                what.append("fields: %s -> %s" % ("; ".join(_vis_fields(a)), "; ".join(_vis_fields(b))))
            if pm.visual_title(a) != pm.visual_title(b):
                what.append("title \"%s\" -> \"%s\"" % (pm.visual_title(a), pm.visual_title(b)))
            if pm.visual_type(a) != pm.visual_type(b):
                what.append("type %s -> %s" % (pm.visual_type(a), pm.visual_type(b)))
            if not what and json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True):
                what.append("formatting or filters")
            if what:
                lines.append("visual changed: %s / %s: %s" % (dn, vf, ", ".join(what)))
        for vf in ov:
            if vf not in nv:
                lines.append("visual removed: %s / %s" % (dn, vf))
    for f, q in op.items():
        if f not in np_:
            lines.append("page removed: %s \"%s\"" % (f, (q["json"] or {}).get("displayName", f)))
    # files changed outside the model tables and the report pages
    now, old = _tree(project["root"]), _tree(baseline)
    for relp in sorted(set(now) | set(old)):
        if relp in now and relp in old and filecmp.cmp(now[relp], old[relp], shallow=False):
            continue
        parts = relp.split("/")
        if "tables" in parts and relp.endswith(".tmdl") or "pages" in parts and relp.endswith(".json"):
            continue
        change = "added" if relp not in old else "removed" if relp not in now else "modified"
        lines.append("other file %s: %s" % (change, relp))
    return lines


def filter_issues(items, page=None, codes=None, no_known=False):
    out = []
    for i in items:
        if no_known and i["message"].startswith("(known before onboarding"):
            continue
        if codes and i["code"] not in codes:
            continue
        if page:
            f = i["file"]
            if "/pages/" in f and ("/pages/%s/" % page) not in f and not f.endswith("/pages/pages.json"):
                continue
        out.append(i)
    return out


def by_code(items):
    counts = {}
    for i in items:
        counts[i["code"]] = counts.get(i["code"], 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


# --------------------------------------------------------------------------- output

def positions(report, wanted):
    rows = []
    for page in report["pages"]:
        dn = (page["json"] or {}).get("displayName", "")
        if wanted not in (page["folder"], dn) and wanted.lower() not in dn.lower():
            continue
        print("page %s  \"%s\"  %sx%s" % (page["folder"], dn, (page["json"] or {}).get("width"), (page["json"] or {}).get("height")))
        for vis in page["visuals"]:
            if not vis["json"]:
                continue
            p = pm.position(vis["json"])
            roles = {}
            for f in pm.projections(vis["json"]):
                label = "[%s]" % f["name"] if f["kind"] == "measure" else "%s[%s]" % (f["table"], f["name"])
                roles.setdefault(f["role"], []).append(label)
            fields = "; ".join("%s: %s" % (r, ", ".join(v)) for r, v in roles.items())
            rows.append((p["y"] or 0, p["x"] or 0, vis["folder"], pm.visual_type(vis["json"]), p,
                         pm.visual_title(vis["json"]), fields))
        print("%-22s %-22s %7s %7s %7s %7s %6s %6s  %s" % ("visual", "type", "x", "y", "width", "height", "z", "tab", "title | fields"))
        for _y, _x, name, vtype, p, title, fields in sorted(rows, key=lambda r: (r[0], r[1])):
            print("%-22s %-22s %7g %7g %7g %7g %6s %6s  %s | %s" % (name, (vtype or "")[:22], p["x"], p["y"], p["width"], p["height"],
                                                                  p["z"], p["tabOrder"], title or "(no title)", fields))
        rows = []
        print()


LINE_BASED = ("TMDL_INDENT", "TMDL_EOL", "TMDL_ENCODING", "JSON_EOL", "JSON_ENCODING")


def issue_key(i):
    """Identity of an issue for the known-issues list. Line-based codes are matched per file."""
    if i.get("code") in LINE_BASED:
        return (i.get("code"), i.get("file"))
    return (i.get("code"), i.get("file"), i.get("where"), i.get("message", "").replace("(known before onboarding, left as is) ", ""))


def run(path, baseline=None, fix=False, allow_pages=()):
    project = pm.find_project(path)
    cfg = pm.load_config(project)
    issues = Issues(project)
    model = pm.load_model(project["model_dir"])
    fixed = check_text_format(project, model, issues, fix)
    if fixed:
        model = pm.load_model(project["model_dir"])
    idx = check_model(project, model, issues, cfg)
    report = pm.load_report(project["report_dir"])
    stats = check_report(project, report, idx, issues, set(allow_pages), cfg)
    stats.update({"tables": len(model["tables"]),
                  "columns": sum(len(t["columns"]) for t in model["tables"]),
                  "measures": sum(len(t["measures"]) for t in model["tables"]),
                  "relationships": len(model["relationships"])})
    changed = check_baseline(project, baseline, issues, set(allow_pages)) if baseline else None
    known = {issue_key(k) for k in cfg.get("known_issues", [])}
    for i in issues.items:
        if i["level"] == "error" and issue_key(i) in known:
            i["level"] = "warning"
            i["message"] = "(known before onboarding, left as is) " + i["message"]
    errors = [i for i in issues.items if i["level"] == "error"]
    warnings = [i for i in issues.items if i["level"] == "warning"]
    result = {"ok": not errors, "project": project["root"], "onboarded": cfg["_exists"],
              "report_format": project["report_format"], "errors": errors, "warnings": warnings,
              "stats": stats, "fixed_files": fixed}
    if changed is not None:
        result["changed_files"] = changed
    return result


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Offline checks of a Power BI project (PBIP).")
    ap.add_argument("project", help="project folder (the one that holds the .pbip file)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--baseline", help="backup folder to compare with (lists changed files, protects legacy pages)")
    ap.add_argument("--fix-eol", action="store_true", help="normalise encoding and line endings before checking")
    ap.add_argument("--allow-page", action="append", default=[], metavar="FOLDER",
                    help="legacy page folder this run is allowed to modify (repeatable)")
    ap.add_argument("--positions", metavar="PAGE", help="print the layout table of one page (folder or display name) and exit")
    ap.add_argument("--grid", action="store_true", help="print the page grid of this project (slots in pixels) as JSON and exit")
    ap.add_argument("--page", metavar="FOLDER", help="only the issues of this page (model issues are kept)")
    ap.add_argument("--errors-only", action="store_true", help="do not list the warnings (their counts stay)")
    ap.add_argument("--no-known", action="store_true", help="hide the issues that existed before onboarding")
    ap.add_argument("--codes", metavar="A,B", help="only these issue codes, e.g. GRID,Z_ORDER")
    ap.add_argument("--spec", metavar="FILE", help="verify that every measure, page and visual of this analyst spec exists")
    ap.add_argument("--diff", metavar="BACKUP", help="what changed since this backup (measures, pages, visuals); implies --baseline")
    ap.add_argument("--full", action="store_true", help="with --json: the complete result (every warning)")
    args = ap.parse_args()
    try:
        if args.grid:
            project = pm.find_project(args.project)
            cfg = pm.load_config(project)
            print(json.dumps({"page": cfg["page"], "slots": pm.grid_slots(cfg)}, indent=1))
            return 0
        if args.positions:
            project = pm.find_project(args.project)
            positions(pm.load_report(project["report_dir"]), args.positions)
            return 0
        baseline = args.baseline or args.diff
        result = run(args.project, baseline, args.fix_eol, args.allow_page)
        project = pm.find_project(args.project)
        if args.spec:
            spec = pm.load_json(args.spec)
            result["spec_missing"] = spec_check(spec, pm.load_model(project["model_dir"]),
                                               pm.load_report(project["report_dir"]), pm.load_config(project), args.page)
        if args.diff:
            result["diff"] = semantic_diff(project, args.diff)
    except pm.ProjectError as e:
        print("ERROR: %s" % e)
        return 2
    except (OSError, ValueError) as e:
        print("ERROR: %s" % e)
        return 2
    codes = {c.strip() for c in args.codes.split(",") if c.strip()} if args.codes else None
    shown_errors = filter_issues(result["errors"], args.page, codes, args.no_known)
    shown_warnings = [] if args.errors_only else filter_issues(result["warnings"], args.page, codes, args.no_known)
    ok = result["ok"] and not result.get("spec_missing")
    if args.json:
        if args.full:
            print(json.dumps(result, ensure_ascii=False, indent=1))
        else:
            slim = {"ok": ok, "errors": shown_errors, "warnings": shown_warnings,
                    "counts": {"errors": len(result["errors"]), "warnings": len(result["warnings"]),
                               "warnings_by_code": by_code(result["warnings"])},
                    "stats": result["stats"], "fixed_files": result["fixed_files"]}
            for k in ("changed_files", "spec_missing", "diff"):
                if k in result:
                    slim[k] = result[k]
            print(json.dumps(slim, ensure_ascii=False, indent=1))
    else:
        for i in shown_errors + shown_warnings:
            print("%-7s %-18s %s | %s | %s" % (i["level"].upper(), i["code"], i["file"], i["where"], i["message"]))
        if result["fixed_files"]:
            print("normalised line endings: %s" % ", ".join(result["fixed_files"]))
        if "spec_missing" in result:
            print("SPEC: ok - every measure, page and visual of the spec is in the project" if not result["spec_missing"]
                  else "SPEC: %d item(s) missing:\n  " % len(result["spec_missing"]) + "\n  ".join(result["spec_missing"]))
        if "diff" in result:
            print("DIFF vs backup: %d change(s)" % len(result["diff"]))
            for line in result["diff"]:
                print("  " + line)
        elif "changed_files" in result:
            print("changed vs baseline: %d file(s)" % len(result["changed_files"]))
            for c in result["changed_files"]:
                print("  %-8s %s" % (c["change"], c["path"]))
        s = result["stats"]
        hidden = len(result["warnings"]) - len(shown_warnings)
        print("%s: %d error(s), %d warning(s)%s - %d tables, %d measures, %d pages, %d visuals, %d field references checked"
              % ("PASS" if ok else "FAIL", len(result["errors"]), len(result["warnings"]),
                 " (%d not listed; by code: %s)" % (hidden, ", ".join("%s %d" % kv for kv in by_code(result["warnings"]).items())) if hidden else "",
                 s["tables"], s["measures"], s["pages"], s["visuals"], s["field_refs"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
