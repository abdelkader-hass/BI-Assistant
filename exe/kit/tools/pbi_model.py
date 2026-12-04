"""Shared loader for a Power BI project in text format (PBIP).

Reads the semantic model (TMDL) and the report (PBIR) into plain dictionaries.
Used by check_pbip.py and gen_docs.py. Standard library only (run with `py`).
"""
import json
import os
import re

AGG_NAMES = {0: "Sum", 1: "Average", 2: "CountDistinct", 3: "Min", 4: "Max",
             5: "Count", 6: "Median", 7: "StdDev", 8: "Variance"}

TYPE_LABELS = {
    "slicer": "Slicer", "listSlicer": "List slicer", "textSlicer": "Text slicer",
    "card": "Card", "tableEx": "Table", "pivotTable": "Matrix",
    "lineChart": "Line chart", "clusteredColumnChart": "Column chart",
    "clusteredBarChart": "Bar chart", "donutChart": "Donut chart",
    "stackedAreaChart": "Stacked area", "areaChart": "Area chart",
    "columnChart": "Stacked column chart", "barChart": "Stacked bar chart",
    "pieChart": "Pie chart", "multiRowCard": "Multi-row card", "kpi": "KPI",
    "textbox": "Text box", "shape": "Shape", "image": "Image",
    "lineClusteredColumnComboChart": "Line and column chart",
}

STRUCTURED_PAGE = re.compile(r"^a(\d+)c0new0")


class ProjectError(Exception):
    pass


# --------------------------------------------------------------------------- files

def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_text(path):
    data = read_bytes(path)
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    return data.decode("utf-8")


def load_json(path):
    return json.loads(read_text(path))


def find_project(path):
    """Return the folders of the project: root, pbip file, report dir, model dir."""
    path = os.path.abspath(path)
    if os.path.isfile(path) and path.lower().endswith(".pbip"):
        root, pbips = os.path.dirname(path), [path]
    elif os.path.isdir(path):
        root = path
        pbips = sorted(os.path.join(root, n) for n in os.listdir(root) if n.lower().endswith(".pbip"))
    else:
        raise ProjectError("Folder not found: %s" % path)
    if not pbips:
        raise ProjectError("No .pbip file in %s - this is not a Power BI project folder." % root)
    if len(pbips) > 1:
        raise ProjectError("Several .pbip files in %s - pass the .pbip file itself." % root)
    pbip = load_json(pbips[0])
    try:
        report_rel = pbip["artifacts"][0]["report"]["path"]
    except (KeyError, IndexError, TypeError):
        raise ProjectError("%s has no artifacts[0].report.path" % pbips[0])
    report_dir = os.path.normpath(os.path.join(root, report_rel))
    pbir_path = os.path.join(report_dir, "definition.pbir")
    if not os.path.isfile(pbir_path):
        raise ProjectError("Missing %s" % pbir_path)
    pbir = load_json(pbir_path)
    try:
        model_rel = pbir["datasetReference"]["byPath"]["path"]
    except (KeyError, TypeError):
        raise ProjectError("definition.pbir does not reference the model by path")
    model_dir = os.path.normpath(os.path.join(report_dir, model_rel))
    if not os.path.isfile(os.path.join(model_dir, "definition", "model.tmdl")):
        raise ProjectError("The semantic model is not in TMDL format (no definition/model.tmdl in %s). In Power BI "
                           "Desktop: Options > Preview features > enable the TMDL format, then save the project." % model_dir)
    # PBIR = one folder per page and visual. The older format keeps the whole report in one report.json.
    pbir = os.path.isfile(os.path.join(report_dir, "definition", "pages", "pages.json"))
    return {"root": root, "pbip": pbips[0], "report_dir": report_dir, "model_dir": model_dir,
            "report_format": "pbir" if pbir else "legacy"}


def rel(project, path):
    return os.path.relpath(path, project["root"]).replace("\\", "/")


# --------------------------------------------------------------------------- project conventions

CONFIG_NAME = "pbi_project.json"
BASE_PAGE = (1280, 720)
BASE_GRID = {"slicer_x": 8, "slicer_y": 6, "slicer_h": 62, "slicer_gap": 6, "card_y": 76, "card_h": 84,
             "content_left": 20, "content_right": 1260, "content_top": 176, "gap": 8,
             "main_h": 300, "main_left_w": 740, "bottom_h": 212}
DEFAULT_CONFIG = {"pbip": None, "title": None, "subtitle": "", "measure_table": "_Measures",
                  "numbered_folders": True, "helper_folder": "99 Helpers", "title_language": "French",
                  "page": {"width": BASE_PAGE[0], "height": BASE_PAGE[1]}, "grid": dict(BASE_GRID),
                  "known_issues": []}


def scaled_grid(width, height):
    """The standard grid, scaled from 1280x720 to another page size."""
    sx, sy = width / float(BASE_PAGE[0]), height / float(BASE_PAGE[1])
    horizontal = ("slicer_x", "slicer_gap", "content_left", "content_right", "gap", "main_left_w")
    return {k: int(round(v * (sx if k in horizontal else sy))) for k, v in BASE_GRID.items()}


def config_path(project):
    return os.path.join(project["root"], "docs", CONFIG_NAME)


def load_config(project):
    """Conventions of this project (docs/pbi_project.json, written by tools/onboard_pbip.py).
    Missing file or missing keys fall back to DEFAULT_CONFIG."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = config_path(project)
    cfg["_exists"] = os.path.isfile(path)
    if cfg["_exists"]:
        try:
            data = load_json(path)
        except ValueError as e:
            raise ProjectError("docs/%s is not valid JSON: %s" % (CONFIG_NAME, e))
        for k, v in data.items():
            if k == "grid" and isinstance(v, dict):
                cfg["grid"].update(v)
            else:
                cfg[k] = v
    if not cfg.get("title"):
        cfg["title"] = os.path.splitext(os.path.basename(project["pbip"]))[0]
    return cfg


def grid_slots(cfg):
    """Named slots of the page grid, in pixels: what the analyst names and the builder places."""
    g = cfg["grid"]
    left, right, gap = g["content_left"], g["content_right"], g["gap"]
    width = right - left
    slots = {"slicer_row": {"x": g["slicer_x"], "y": g["slicer_y"], "height": g["slicer_h"], "gap": g["slicer_gap"],
                            "rule": "first slicer at x, next x = previous x + previous width + gap"}}
    for n in (5, 4):
        w = int((width - (n - 1) * gap) / n / 10) * 10
        cards, x = [], left
        for i in range(n):
            cw = w if i < n - 1 else right - x
            cards.append({"slot": "card:%d" % (i + 1), "x": x, "y": g["card_y"], "width": cw, "height": g["card_h"]})
            x += w + gap
        slots["cards%d" % n] = cards
    right_x = left + g["main_left_w"] + gap
    bottom_y = g["content_top"] + g["main_h"] + gap
    slots["main-left"] = {"x": left, "y": g["content_top"], "width": g["main_left_w"], "height": g["main_h"]}
    slots["main-right"] = {"x": right_x, "y": g["content_top"], "width": right - right_x, "height": g["main_h"]}
    slots["bottom"] = {"x": left, "y": bottom_y, "width": width, "height": g["bottom_h"]}
    slots["table-full"] = {"x": left, "y": g["content_top"], "width": width,
                           "height": bottom_y + g["bottom_h"] - g["content_top"]}
    slots["z_bands"] = {"slicers": "9000+", "cards": "6000+", "charts and tables": "2000+"}
    return slots


# --------------------------------------------------------------------------- TMDL

def unquote(name):
    name = name.strip()
    if len(name) >= 2 and name[0] == "'" and name[-1] == "'":
        return name[1:-1].replace("''", "'")
    return name


def split_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def indent_of(line):
    n = 0
    while n < len(line) and line[n] == "\t":
        n += 1
    return n


def _take_body(lines, i, min_indent):
    """Collect the expression lines starting at index i (indent >= min_indent)."""
    body, j = [], i
    while j < len(lines):
        line = lines[j]
        if line.strip() == "":
            k = j
            while k < len(lines) and lines[k].strip() == "":
                k += 1
            if k < len(lines) and indent_of(lines[k]) >= min_indent:
                body.extend([""] * (k - j))
                j = k
                continue
            break
        if indent_of(line) < min_indent:
            break
        body.append(line)
        j += 1
    tabs = [indent_of(b) for b in body if b.strip()]
    cut = min(tabs) if tabs else 0
    out = [b[cut:] if b.strip() else "" for b in body]
    if out and out[0].strip() == "```":
        out = out[1:]
        if out and out[-1].strip() == "```":
            out = out[:-1]
    return "\n".join(out).rstrip(), j


_QNAME = r"('(?:[^']|'')*'|[^\s=:]+)"
_RE_OBJ = re.compile(r"^(table|column|measure|partition|expression|relationship|hierarchy|calculationGroup)\s+"
                     r"('(?:[^']|'')*'|[^=]+?)\s*(?:=\s*(.*))?$")
_RE_ANNOT = re.compile(r"^(annotation|extendedProperty)\s+" + _QNAME + r"\s*=\s*(.*)$")
_RE_PROP = re.compile(r"^([A-Za-z_]\w*)\s*:\s*(.*)$")
_RE_EXPR_PROP = re.compile(r"^([A-Za-z_]\w*)\s*=\s*(.*)$")


def _new_obj(kind, name, line, desc, inline):
    return {"kind": kind, "name": unquote(name), "line": line, "description": " ".join(desc).strip(),
            "props": {}, "annotations": {}, "expression": inline}


def parse_tmdl(path, top_kind):
    """Parse one TMDL file. top_kind is the keyword found at indent 0
    ('table', 'expression' or 'relationship'). Returns the list of top objects;
    each has props, annotations, expression and children (columns, measures, partitions)."""
    lines = split_lines(read_text(path))
    tops, top, cur, desc = [], None, None, []
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        if not s:
            i += 1
            continue
        ind = indent_of(raw)
        if s.startswith("///"):
            desc.append(s[3:].strip())
            i += 1
            continue
        m = _RE_OBJ.match(s) if ind <= 1 else None
        if m and ((ind == 0 and m.group(1) == top_kind) or (ind == 1 and top is not None and m.group(1) != top_kind)):
            kind, name, inline = m.group(1), m.group(2), m.group(3)
            obj = _new_obj(kind, name, i + 1, desc, inline)
            desc = []
            i += 1
            if inline is not None and inline.strip() in ("", "```"):
                obj["expression"], i = _take_body(lines, i, ind + 2)
            elif inline is not None:
                more, j = _take_body(lines, i, ind + 2)
                if more:
                    obj["expression"] = inline + "\n" + more
                    i = j
            if kind == "partition":
                obj["partition_kind"] = (inline or "").strip()
                obj["expression"] = None
            if ind == 0:
                obj["children"] = []
                tops.append(obj)
                top, cur = obj, obj
            else:
                top["children"].append(obj)
                cur = obj
            continue
        desc = []
        target = None
        if cur is not None and ind == (0 if cur is top else 1) + 1:
            target = cur
        elif top is not None and ind == 1:
            target, cur = top, top
        if target is None:
            i += 1
            continue
        m = _RE_ANNOT.match(s)
        if m:
            value = m.group(3)
            i += 1
            if value.strip() == "":
                value, i = _take_body(lines, i, ind + 2)
            if m.group(1) == "annotation":
                target["annotations"][unquote(m.group(2))] = value
            else:
                target["props"]["extendedProperty:" + unquote(m.group(2))] = value
            continue
        m = _RE_PROP.match(s)
        if m:
            target["props"][m.group(1)] = m.group(2).strip()
            i += 1
            continue
        m = _RE_EXPR_PROP.match(s)
        if m:
            value = m.group(2)
            i += 1
            if value.strip() in ("", "```"):
                value, i = _take_body(lines, i, ind + 2)
            if m.group(1) == "source":
                target["expression"] = value
            else:
                target["props"][m.group(1)] = value
            continue
        target["props"][s] = True
        i += 1
    return tops


def _split_col_ref(ref):
    m = re.match(r"^('(?:[^']|'')*'|[^.]+)\.('(?:[^']|'')*'|.+)$", ref.strip())
    if not m:
        return None, None
    return unquote(m.group(1)), unquote(m.group(2))


def load_model(model_dir):
    """Load the whole semantic model. Parse problems are collected in model['problems']."""
    d = os.path.join(model_dir, "definition")
    model = {"dir": d, "tables": [], "expressions": [], "relationships": [], "ref_tables": [],
             "query_order": [], "problems": [], "tmdl_files": []}
    for base, _dirs, files in os.walk(d):
        for n in sorted(files):
            if n.lower().endswith(".tmdl"):
                model["tmdl_files"].append(os.path.join(base, n))
    tdir = os.path.join(d, "tables")
    for n in sorted(os.listdir(tdir), key=str.lower) if os.path.isdir(tdir) else []:
        if not n.lower().endswith(".tmdl"):
            continue
        path = os.path.join(tdir, n)
        try:
            tops = parse_tmdl(path, "table")
        except (UnicodeDecodeError, OSError) as e:
            model["problems"].append((path, "cannot read: %s" % e))
            continue
        if len(tops) != 1:
            model["problems"].append((path, "expected exactly one table, found %d" % len(tops)))
            if not tops:
                continue
        t = tops[0]
        table = {"name": t["name"], "file": path, "line": t["line"], "description": t["description"],
                 "props": t["props"], "annotations": t["annotations"], "columns": [], "measures": [],
                 "partitions": []}
        for c in t["children"]:
            c["table"] = table["name"]
            c["file"] = path
            c["hidden"] = bool(c["props"].get("isHidden"))
            if c["kind"] == "column":
                table["columns"].append(c)
            elif c["kind"] == "measure":
                table["measures"].append(c)
            elif c["kind"] == "partition":
                table["partitions"].append(c)
        model["tables"].append(table)
    path = os.path.join(d, "expressions.tmdl")
    if os.path.isfile(path):
        for e in parse_tmdl(path, "expression"):
            e["file"] = path
            model["expressions"].append(e)
    path = os.path.join(d, "relationships.tmdl")
    if os.path.isfile(path):
        for r in parse_tmdl(path, "relationship"):
            ft, fc = _split_col_ref(r["props"].get("fromColumn", ""))
            tt, tc = _split_col_ref(r["props"].get("toColumn", ""))
            model["relationships"].append({
                "name": r["name"], "line": r["line"], "file": path,
                "from_table": ft, "from_column": fc, "to_table": tt, "to_column": tc,
                "from_cardinality": r["props"].get("fromCardinality", "many"),
                "to_cardinality": r["props"].get("toCardinality", "one"),
                "both": r["props"].get("crossFilteringBehavior") == "bothDirections",
                "active": str(r["props"].get("isActive", "true")).lower() != "false"})
    path = os.path.join(d, "model.tmdl")
    if os.path.isfile(path):
        for line in split_lines(read_text(path)):
            m = re.match(r"^ref table\s+(.+)$", line.strip())
            if m:
                model["ref_tables"].append(unquote(m.group(1)))
            m = re.match(r"^annotation PBI_QueryOrder\s*=\s*(\[.*\])\s*$", line.strip())
            if m:
                try:
                    model["query_order"] = json.loads(m.group(1))
                except ValueError:
                    model["problems"].append((path, "PBI_QueryOrder is not valid JSON"))
    return model


def strip_dax(code):
    """DAX without comments (--, //, /* */) and with string literals emptied. Returns (code, string literals)."""
    out, strings, i, n = [], [], 0, len(code or "")
    code = code or ""
    while i < n:
        ch = code[i]
        two = code[i:i + 2]
        if ch == '"':
            j = i + 1
            buf = []
            while j < n:
                if code[j] == '"':
                    if code[j + 1:j + 2] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(code[j])
                j += 1
            strings.append("".join(buf))
            out.append('""')
            i = j + 1
        elif two in ("--", "//"):
            j = code.find("\n", i)
            i = n if j < 0 else j
        elif two == "/*":
            j = code.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out), strings


_RE_DAX_QUOTED = re.compile(r"'((?:[^']|'')+)'(?:\s*\[([^\]]+)\])?")
_RE_DAX_BTABLE = re.compile(r"(?<![\w'\]])([A-Za-z_]\w*)\[([^\]]+)\]")
_RE_DAX_BARE = re.compile(r"(?<![\w'\]])\[([^\]]+)\]")


def dax_refs(expr, idx):
    """What a DAX expression refers to in the model: {measures: [names], tables: [names], columns: [(table, col)]},
    in order of first appearance. idx = model_index(model)."""
    code, _strings = strip_dax(expr)
    measures, tables, columns = [], [], []

    def add(lst, item):
        if item not in lst:
            lst.append(item)

    for m in _RE_DAX_QUOTED.finditer(code):
        table = m.group(1).replace("''", "'")
        if table in idx["tables"]:
            add(tables, table)
            if m.group(2) is not None:
                if (table, m.group(2)) in idx["columns"]:
                    add(columns, (table, m.group(2)))
                elif idx["measures"].get(m.group(2)) == table:
                    add(measures, m.group(2))
    code = _RE_DAX_QUOTED.sub(lambda q: " " * len(q.group(0)), code)
    for m in _RE_DAX_BTABLE.finditer(code):
        if m.group(1) in idx["tables"]:
            add(tables, m.group(1))
            if (m.group(1), m.group(2)) in idx["columns"]:
                add(columns, (m.group(1), m.group(2)))
            elif idx["measures"].get(m.group(2)) == m.group(1):
                add(measures, m.group(2))
    code = _RE_DAX_BTABLE.sub(lambda q: " " * len(q.group(0)) if q.group(1) in idx["tables"] else q.group(0), code)
    for m in _RE_DAX_BARE.finditer(code):
        if m.group(1) in idx["measures"]:
            add(measures, m.group(1))
    return {"measures": measures, "tables": tables, "columns": columns}


def model_index(model):
    """Lookup sets: columns[(table, column)], measures{name: table}, tables{name}."""
    cols, meas, tables = set(), {}, set()
    for t in model["tables"]:
        tables.add(t["name"])
        for c in t["columns"]:
            cols.add((t["name"], c["name"]))
        for m in t["measures"]:
            meas[m["name"]] = t["name"]
    return {"columns": cols, "measures": meas, "tables": tables}


# --------------------------------------------------------------------------- PBIR

def load_report(report_dir):
    """Load pages and visuals. JSON errors are stored on the item ('error'), never raised."""
    d = os.path.join(report_dir, "definition")
    pdir = os.path.join(d, "pages")
    report = {"dir": d, "pages_file": os.path.join(pdir, "pages.json"), "pageOrder": [],
              "activePageName": None, "pages": [], "error": None, "format": "pbir"}
    if not os.path.isfile(report["pages_file"]):
        report["format"] = "legacy"
        return report
    try:
        meta = load_json(report["pages_file"])
        report["pageOrder"] = list(meta.get("pageOrder", []))
        report["activePageName"] = meta.get("activePageName")
    except (OSError, ValueError) as e:
        report["error"] = str(e)
    folders = sorted(n for n in os.listdir(pdir) if os.path.isdir(os.path.join(pdir, n))) if os.path.isdir(pdir) else []
    order = {name: i for i, name in enumerate(report["pageOrder"])}
    folders.sort(key=lambda n: (order.get(n, 10 ** 6), n))
    for folder in folders:
        pf = os.path.join(pdir, folder, "page.json")
        page = {"folder": folder, "file": pf, "json": None, "error": None, "visuals": []}
        try:
            page["json"] = load_json(pf)
        except (OSError, ValueError) as e:
            page["error"] = str(e)
        vdir = os.path.join(pdir, folder, "visuals")
        for vf in sorted(os.listdir(vdir)) if os.path.isdir(vdir) else []:
            if not os.path.isdir(os.path.join(vdir, vf)):
                continue
            path = os.path.join(vdir, vf, "visual.json")
            vis = {"folder": vf, "file": path, "json": None, "error": None}
            try:
                vis["json"] = load_json(path)
            except (OSError, ValueError) as e:
                vis["error"] = str(e)
            page["visuals"].append(vis)
        report["pages"].append(page)
    return report


def is_structured(page_folder):
    return bool(STRUCTURED_PAGE.match(page_folder))


def _entity(expression, aliases):
    ref = (expression or {}).get("SourceRef", {})
    if "Entity" in ref:
        return ref["Entity"]
    if "Source" in ref:
        return (aliases or {}).get(ref["Source"])
    return None


def field_of(expr, aliases=None):
    """Turn a PBIR field expression into {kind, table, name, agg} (or None)."""
    if not isinstance(expr, dict):
        return None
    if "Column" in expr:
        c = expr["Column"]
        return {"kind": "column", "table": _entity(c.get("Expression"), aliases), "name": c.get("Property"), "agg": ""}
    if "Measure" in expr:
        c = expr["Measure"]
        return {"kind": "measure", "table": _entity(c.get("Expression"), aliases), "name": c.get("Property"), "agg": ""}
    if "Aggregation" in expr:
        a = expr["Aggregation"]
        inner = field_of(a.get("Expression"), aliases)
        if inner:
            inner["agg"] = AGG_NAMES.get(a.get("Function"), "Agg%s" % a.get("Function"))
        return inner
    if "HierarchyLevel" in expr:
        h = expr["HierarchyLevel"]
        hier = (h.get("Expression") or {}).get("Hierarchy", {})
        return {"kind": "hierarchy", "table": _entity(hier.get("Expression"), aliases),
                "name": "%s.%s" % (hier.get("Hierarchy"), h.get("Level")), "agg": ""}
    return None


def visual_type(vjson):
    v = (vjson or {}).get("visual")
    if isinstance(v, dict):
        return v.get("visualType")
    if "visualGroup" in (vjson or {}):
        return "visualGroup"
    return None


def literal_text(node):
    try:
        value = node["expr"]["Literal"]["Value"]
    except (KeyError, TypeError):
        return None
    if isinstance(value, str) and len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def visual_title(vjson):
    try:
        props = vjson["visual"]["visualContainerObjects"]["title"][0]["properties"]
    except (KeyError, IndexError, TypeError):
        return None
    return literal_text(props.get("text"))


def projections(vjson):
    """Fields bound to the visual's roles, in role order: list of
    {role, kind, table, name, agg, label, queryRef, nativeQueryRef}. Field parameters come as kind 'param'."""
    out = []
    try:
        state = vjson["visual"]["query"]["queryState"]
    except (KeyError, TypeError):
        return out
    for role, body in state.items():
        if not isinstance(body, dict):
            continue
        for p in body.get("projections", []) or []:
            f = field_of(p.get("field"))
            if not f:
                continue
            f.update({"role": role, "label": p.get("displayName"), "queryRef": p.get("queryRef"),
                      "nativeQueryRef": p.get("nativeQueryRef")})
            out.append(f)
        for fp in body.get("fieldParameters", []) or []:
            f = field_of(fp.get("parameterExpr"))
            if f:
                f.update({"role": role, "kind": "param", "label": "", "queryRef": None, "nativeQueryRef": None})
                out.append(f)
    return out


def all_field_refs(node, aliases=None, path=""):
    """Yield every Column / Measure reference anywhere in a visual or page json
    (projections, sort, filters, formatting selectors): (kind, table, name, json path)."""
    if isinstance(node, dict):
        if isinstance(node.get("From"), list):
            aliases = dict(aliases or {})
            for f in node["From"]:
                if isinstance(f, dict) and "Name" in f and "Entity" in f:
                    aliases[f["Name"]] = f["Entity"]
        for key in ("Column", "Measure"):
            c = node.get(key)
            if isinstance(c, dict) and "Property" in c and isinstance(c.get("Expression"), dict) \
                    and "SourceRef" in c["Expression"]:
                yield (key.lower(), _entity(c["Expression"], aliases), c["Property"], path + "/" + key)
        for k, v in node.items():
            for item in all_field_refs(v, aliases, path + "/" + str(k)):
                yield item
    elif isinstance(node, list):
        for n, v in enumerate(node):
            for item in all_field_refs(v, aliases, "%s[%d]" % (path, n)):
                yield item


def position(vjson):
    p = (vjson or {}).get("position") or {}
    return {k: p.get(k) for k in ("x", "y", "z", "width", "height", "tabOrder")}
