"""Writes measures, pages and visuals into a Power BI project (TMDL model + PBIR report) from an analyst spec.

    py tools/pbi_write.py "<project>" add-measure --spec FILE [--name N]        every measure of the spec (or one)
    py tools/pbi_write.py "<project>" set-measure "<name>" [--dax FILE] [--format F] [--folder D]
                                                 [--description T] [--hidden true|false]
    py tools/pbi_write.py "<project>" add-page --spec FILE                     page.json + pageOrder; prints the ids
    py tools/pbi_write.py "<project>" add-visual --spec FILE --page FOLDER [--name N] [--replace]
    py tools/pbi_write.py "<project>" set-fields "<page>" "<visual>" --spec FILE --name N
    py tools/pbi_write.py "<project>" set-position "<page>" "<visual>" X Y W H [--z Z]
    py tools/pbi_write.py "<project>" apply-layout "<page>"                    put the visuals of a structured page on the grid

Every command validates against the model first (tables, columns, measures, DAX references) and refuses to write
when something does not resolve. Files are written with the project's conventions (TAB indentation, CRLF, fresh
lineageTag). Existing files are changed in place, only in the block concerned. Protected files are never touched
(.pbi, StaticResources, cultures, report.json, definition.pbir/pbism, activePageName); legacy pages (folder not
`a<n>c0new0...`) only with --allow-legacy, and never re-laid out.

Each command prints one JSON line per object written ({"ok": true, ...}) or {"ok": false, "error": ...}; exit 1 on
error, 2 when the folder is not a project.
"""
import argparse
import json
import os
import re
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pbi_model as pm  # noqa: E402
import check_pbip  # noqa: E402
import new_ids  # noqa: E402

VISUAL_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.12.0/schema.json"
PAGE_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.1.0/schema.json"
NUMERIC_FORMAT = re.compile(r"^[#,0.\s]+$")
TITLE_SIZE = {"slicer": "10D"}
Z_BASE = {"slicer": 9000, "card": 6000, "content": 2000}
DEFAULT_SLICER_WIDTH = 160


class WriteError(Exception):
    pass


# --------------------------------------------------------------------------- helpers

def out(obj):
    print(json.dumps(obj, ensure_ascii=False))


def load(path):
    project = pm.find_project(path)
    cfg = pm.load_config(project)
    model = pm.load_model(project["model_dir"])
    return {"project": project, "cfg": cfg, "model": model, "idx": pm.model_index(model),
            "all_columns": {c for _t, c in pm.model_index(model)["columns"]}}


def read_spec(path):
    try:
        spec = pm.load_json(path)
    except (OSError, ValueError) as e:
        raise WriteError("cannot read the spec %s: %s" % (path, e))
    if not isinstance(spec, dict):
        raise WriteError("the spec must be a JSON object")
    return spec


def literal(value):
    return "'%s'" % str(value).replace("'", "''")


def lit(value):
    return {"expr": {"Literal": {"Value": value}}}


def write_json(path, obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2).replace("\n", "\r\n") + "\r\n"
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def find_table(ctx, name):
    for t in ctx["model"]["tables"]:
        if t["name"] == name:
            return t
    raise WriteError("table \"%s\" does not exist" % name)


def quote_name(name):
    return name if re.match(r"^\w+$", name) else "'%s'" % name.replace("'", "''")


def structured_or_allowed(folder, allow):
    if not pm.is_structured(folder) and not allow:
        raise WriteError("page %s is a legacy page (not built by the agents): pass --allow-legacy to change its "
                         "fields or titles; it is never re-laid out" % folder)


# --------------------------------------------------------------------------- measures (TMDL)

def dax_lines(dax):
    if isinstance(dax, list):
        lines = [str(x) for x in dax]
    else:
        lines = str(dax or "").replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise WriteError("the measure has no DAX")
    # Keep the relative indentation of the DAX, written with spaces after the tabs.
    lead = min(len(l) - len(l.lstrip(" \t")) for l in lines if l.strip())
    return [l[lead:].replace("\t", "    ").rstrip() if l.strip() else "" for l in lines]


def measure_block(name, description, dax, fmt, folder, hidden, tag, extra_props=None, annotations=None):
    lines = []
    if description:
        for d in str(description).strip().splitlines():
            lines.append("\t/// " + d.strip())
    body = dax_lines(dax)
    if len(body) == 1:
        lines.append("\tmeasure %s = %s" % (quote_name(name), body[0].strip()))
    else:
        lines.append("\tmeasure %s =" % quote_name(name))
        lines += ["\t\t\t" + l if l else "" for l in body]
    if fmt:
        lines.append("\t\tformatString: " + fmt)
    if hidden:
        lines.append("\t\tisHidden")
    if folder:
        lines.append("\t\tdisplayFolder: " + folder)
    lines.append("\t\tlineageTag: " + tag)
    for k, v in (extra_props or {}).items():
        lines.append("\t\t%s: %s" % (k, v))
    ann = dict(annotations) if annotations is not None else (
        {"PBI_FormatHint": '{"isGeneralNumber":true}'} if fmt and NUMERIC_FORMAT.match(fmt) else {})
    if ann:
        lines.append("")
        for k, v in ann.items():
            lines.append("\t\tannotation %s = %s" % (k, v))
    return lines


def validate_measure(ctx, name, table, dax, folder, hidden, existing=None):
    cfg = ctx["cfg"]
    t = find_table(ctx, table)
    if not name or not name.strip():
        raise WriteError("measure without a name")
    if existing != name and name in ctx["idx"]["measures"]:
        raise WriteError("measure [%s] already exists in table %s" % (name, ctx["idx"]["measures"][name]))
    if any(c["name"] == name for c in t["columns"]):
        raise WriteError("a column of %s is already named \"%s\"" % (table, name))
    if cfg.get("measure_table") and table != cfg["measure_table"]:
        raise WriteError("measures belong in the %s table (docs/pbi_project.json)" % cfg["measure_table"])
    if cfg.get("numbered_folders") and not check_pbip.FOLDER_OK.match(folder or ""):
        raise WriteError("displayFolder must be a numbered folder such as \"05 Contracts\" (found \"%s\")" % folder)
    helper = cfg.get("helper_folder")
    if helper and (folder == helper) != bool(hidden):
        raise WriteError("measures in \"%s\" must be hidden, and hidden measures must be in that folder" % helper)
    problems = check_pbip.check_dax("\n".join(dax_lines(dax)), ctx["idx"], ctx["all_columns"])
    if problems:
        raise WriteError("DAX of [%s]: %s" % (name, "; ".join(problems)))
    return t


def _file_text(path):
    data = pm.read_bytes(path)
    crlf = b"\r\n" in data
    text = data[3:].decode("utf-8") if data[:3] == b"\xef\xbb\xbf" else data.decode("utf-8")
    return pm.split_lines(text), crlf


def _write_lines(path, lines, crlf):
    eol = "\r\n" if crlf else "\n"
    text = eol.join(lines)
    if not text.endswith(eol):
        text += eol
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


_OBJ_START = re.compile(r"^\t(measure|column|partition|hierarchy|annotation|calculationGroup)\b")


def insert_point(lines):
    """Index where a new measure block goes: after the last measure of the table, before the first column,
    partition or table annotation that follows it."""
    last = -1
    for i, l in enumerate(lines):
        if l.startswith("\tmeasure "):
            last = i
    start = last + 1 if last >= 0 else 0
    for i in range(start, len(lines)):
        if _OBJ_START.match(lines[i]) and not lines[i].startswith("\tmeasure "):
            return i
    return len(lines)


def cmd_add_measure(ctx, args):
    spec = read_spec(args.spec)
    items = spec.get("measures") or []
    if args.name:
        items = [m for m in items if m.get("name") == args.name]
        if not items:
            raise WriteError("no measure named \"%s\" in the spec" % args.name)
    if not items:
        out({"ok": True, "written": 0, "note": "the spec has no measures"})
        return 0
    cfg = ctx["cfg"]
    # Validate everything first: helpers may be referenced by the measures that follow them.
    staged = []
    for m in items:
        name = (m.get("name") or "").strip()
        table = m.get("table") or cfg.get("measure_table") or ""
        folder = m.get("folder") or ""
        hidden = bool(m.get("hidden", folder == cfg.get("helper_folder")))
        t = validate_measure(ctx, name, table, m.get("dax"), folder, hidden)
        ctx["idx"]["measures"][name] = table   # visible to the next DAX checks
        staged.append((t, name, m, folder, hidden))
    written = []
    for t, name, m, folder, hidden in staged:
        lines, crlf = _file_text(t["file"])
        at = insert_point(lines)
        block = measure_block(name, m.get("description", ""), m.get("dax"), m.get("format", ""), folder, hidden,
                              str(uuid.uuid4()))
        before = lines[:at]
        while before and not before[-1].strip():
            before.pop()
        after = lines[at:]
        while after and not after[0].strip():
            after.pop(0)
        new = before + [""] + block + [""] + after
        _write_lines(t["file"], new, crlf)
        written.append(name)
        out({"ok": True, "measure": name, "table": t["name"], "file": pm.rel(ctx["project"], t["file"]),
             "folder": folder, "hidden": hidden})
        # keep line numbers valid for the next insert
        ctx["model"] = pm.load_model(ctx["project"]["model_dir"])
        t2 = find_table(ctx, t["name"])
        t.update(t2)
    return 0


def block_range(lines, measure_line):
    """(start, end) of the block of the measure whose `measure` keyword is on 1-based measure_line:
    the /// lines above it included, up to the next object at indent 1 (end excluded)."""
    i = measure_line - 1
    start = i
    while start > 0 and lines[start - 1].startswith("\t///"):
        start -= 1
    end = i + 1
    while end < len(lines) and not _OBJ_START.match(lines[end]):
        end += 1
    while end > i + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end


def cmd_set_measure(ctx, args):
    hit = None
    for t in ctx["model"]["tables"]:
        for m in t["measures"]:
            if m["name"] == args.name:
                hit = (t, m)
    if not hit:
        raise WriteError("measure [%s] does not exist" % args.name)
    t, m = hit
    dax = m["expression"] or ""
    if args.dax:
        dax = pm.read_text(args.dax) if os.path.isfile(args.dax) else args.dax
    fmt = m["props"].get("formatString", "") if args.format is None else args.format
    folder = m["props"].get("displayFolder", "") if args.folder is None else args.folder
    hidden = m["hidden"] if args.hidden is None else args.hidden.lower() in ("1", "true", "yes")
    desc = m["description"] if args.description is None else args.description
    if not any(x is not None for x in (args.dax, args.format, args.folder, args.hidden, args.description)):
        raise WriteError("nothing to change: give --dax, --format, --folder, --description or --hidden")
    validate_measure(ctx, m["name"], t["name"], dax, folder, hidden, existing=m["name"])
    extra = {k: v for k, v in m["props"].items() if k not in ("formatString", "isHidden", "displayFolder", "lineageTag")
             and not k.startswith("extendedProperty:")}
    block = measure_block(m["name"], desc, dax, fmt, folder, hidden, m["props"].get("lineageTag") or str(uuid.uuid4()),
                          extra_props=extra, annotations=m["annotations"] if m["annotations"] else None)
    lines, crlf = _file_text(t["file"])
    start, end = block_range(lines, m["line"])
    _write_lines(t["file"], lines[:start] + block + lines[end:], crlf)
    out({"ok": True, "measure": m["name"], "file": pm.rel(ctx["project"], t["file"]),
         "changed": [k for k, v in (("dax", args.dax), ("format", args.format), ("folder", args.folder),
                                    ("description", args.description), ("hidden", args.hidden)) if v is not None]})
    return 0


# --------------------------------------------------------------------------- pages (PBIR)

def pages_dir(ctx):
    return os.path.join(ctx["project"]["report_dir"], "definition", "pages")


def find_page(ctx, wanted):
    report = pm.load_report(ctx["project"]["report_dir"])
    if report["format"] != "pbir":
        raise WriteError("the report is in the older single-file format: pages cannot be changed")
    for p in report["pages"]:
        if wanted in (p["folder"], (p["json"] or {}).get("displayName")):
            return p
    low = wanted.lower()
    hits = [p for p in report["pages"] if low in (p["json"] or {}).get("displayName", "").lower()]
    if len(hits) == 1:
        return hits[0]
    raise WriteError("page \"%s\" not found (give the folder name)" % wanted)


def find_visual(page, wanted):
    for v in page["visuals"]:
        if v["folder"] == wanted:
            return v
    raise WriteError("visual \"%s\" not found on page %s" % (wanted, page["folder"]))


def cmd_add_page(ctx, args):
    spec = read_spec(args.spec)
    page = spec.get("page") or {}
    if page.get("action", "create") != "create":
        raise WriteError("the spec's page.action is \"%s\", not create" % page.get("action"))
    slug = page.get("slug") or page.get("displayName") or "page"
    ids = new_ids.page_ids(ctx["project"]["root"], slug)
    display = page.get("displayName") or slug
    display = re.sub(r"^\d+(\s*[·\-:.])", "%d\\1" % ids["number"], display)
    cfg = ctx["cfg"]
    folder = os.path.join(pages_dir(ctx), ids["page"])
    if os.path.exists(folder):
        raise WriteError("page folder %s already exists" % ids["page"])
    os.makedirs(os.path.join(folder, "visuals"))
    write_json(os.path.join(folder, "page.json"), {
        "$schema": PAGE_SCHEMA, "name": ids["page"], "displayName": display, "displayOption": "FitToPage",
        "height": cfg["page"]["height"], "width": cfg["page"]["width"],
        "pageBinding": {"name": ids["binding"], "type": "Default", "parameters": []}})
    pages_file = os.path.join(pages_dir(ctx), "pages.json")
    meta = pm.load_json(pages_file)
    meta["pageOrder"] = list(meta.get("pageOrder", [])) + [ids["page"]]
    data = pm.read_bytes(pages_file)
    text = json.dumps(meta, ensure_ascii=False, indent=2)
    with open(pages_file, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", "\r\n") + "\r\n" if b"\r\n" in data else text + "\n")
    out({"ok": True, "page": ids["page"], "binding": ids["binding"], "visual_prefix": ids["visual_prefix"],
         "number": ids["number"], "displayName": display, "folder": pm.rel(ctx["project"], folder)})
    return 0


# --------------------------------------------------------------------------- visuals

def field_ref(ctx, f):
    """Spec field {role, table, column|measure, displayName?} -> (projection json, label)."""
    table = f.get("table") or ""
    if "measure" in f:
        name = f["measure"]
        if ctx["idx"]["measures"].get(name) != table:
            where = ctx["idx"]["measures"].get(name)
            raise WriteError("measure [%s] %s" % (name, "lives in table \"%s\", not \"%s\"" % (where, table) if where
                                                  else "does not exist in the model"))
        field = {"Measure": {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}}
    elif "column" in f:
        name = f["column"]
        if (table, name) not in ctx["idx"]["columns"]:
            hint = " (it is a measure: use \"measure\")" if ctx["idx"]["measures"].get(name) == table else ""
            raise WriteError("column %s[%s] does not exist in the model%s" % (table, name, hint))
        field = {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}}
    else:
        raise WriteError("field without \"column\" or \"measure\": %s" % json.dumps(f, ensure_ascii=False))
    proj = {"field": field, "queryRef": "%s.%s" % (table, name), "nativeQueryRef": f.get("displayName") or name}
    if f.get("displayName"):
        proj["displayName"] = f["displayName"]
    return proj, name


def build_query(ctx, fields, vtype):
    state = {}
    shown = {}
    for f in fields:
        proj, name = field_ref(ctx, f)
        role = f.get("role") or ("Values" if vtype in ("card", "slicer", "tableEx", "multiRowCard") else "Y")
        if role in ("Category", "Rows", "Values") and "Column" in proj["field"] and vtype != "tableEx":
            proj["active"] = True
        label = f.get("displayName") or name
        key = json.dumps(proj["field"], sort_keys=True)
        if label in shown and shown[label] != key:
            raise WriteError("two different fields are shown as \"%s\": give one a displayName" % label)
        shown[label] = key
        state.setdefault(role, {"projections": []})["projections"].append(proj)
    return {"queryState": state}


def title_block(text, vtype):
    return {"title": [{"properties": {"show": lit("true"), "text": lit(literal(text)), "bold": lit("true"),
                                      "fontSize": lit(TITLE_SIZE.get(vtype, "11D"))}}]}


def slicer_objects(v, field):
    objs = {"data": [{"properties": {"mode": lit("'Basic'")}}],
            "items": [{"properties": {"textSize": lit("10D")}}]}
    if v.get("singleSelect"):
        objs["selection"] = [{"properties": {"singleSelect": lit("true"), "strictSingleSelect": lit("true")}}]
    defaults = v.get("default") or []
    if isinstance(defaults, (str, int, float)):
        defaults = [defaults]
    if defaults:
        objs["general"] = [{"properties": {"filter": {"filter": {
            "Version": 2, "From": [{"Name": "s", "Entity": field["table"], "Type": 0}],
            "Where": [{"Condition": {"In": {
                "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": field["column"]}}],
                "Values": [[{"Literal": {"Value": literal(d)}}] for d in defaults]}}}]}}}}]
    return objs


def visual_json(ctx, name, v, pos):
    vtype = v.get("type") or "card"
    fields = v.get("fields") or []
    if not fields:
        raise WriteError("visual \"%s\" has no fields" % v.get("name"))
    vj = {"$schema": VISUAL_SCHEMA, "name": name,
          "position": {"x": pos["x"], "y": pos["y"], "z": pos["z"], "height": pos["height"], "width": pos["width"],
                       "tabOrder": pos["z"]},
          "visual": {"visualType": vtype, "query": build_query(ctx, fields, vtype)}}
    if vtype == "card":
        vj["visual"]["objects"] = {"categoryLabels": [{"properties": {"show": lit("false")}}],
                                   "labels": [{"properties": {"fontSize": lit("20D")}}]}
    elif vtype == "slicer":
        f = fields[0]
        if "column" not in f:
            raise WriteError("a slicer needs a column, not a measure (%s)" % name)
        vj["visual"]["objects"] = slicer_objects(v, f)
    if v.get("title"):
        vj["visual"]["visualContainerObjects"] = title_block(v["title"], vtype)
    vj["visual"]["drillFilterOtherVisuals"] = True
    return vj


def band_of(vtype):
    return check_pbip._band(vtype)


def slot_positions(ctx, visuals):
    """Pixel position of every visual of a spec (list of spec visuals), from their slots. Returns {name: pos}."""
    slots = pm.grid_slots(ctx["cfg"])
    g = ctx["cfg"]["grid"]
    cards = [v for v in visuals if (v.get("slot") or "").startswith("card:")]
    card_slots = {c["slot"]: c for c in (slots["cards5"] if len(cards) >= 5 else slots["cards4"])}
    has_right = any((v.get("slot") or "") == "main-right" for v in visuals)
    pos, x, counters = {}, g["slicer_x"], {"slicer": 0, "card": 0, "content": 0}
    order = sorted(visuals, key=lambda v: _slot_rank(v.get("slot") or ""))
    for v in order:
        slot = v.get("slot") or ""
        vtype = v.get("type") or "card"
        if slot.startswith("slicer:"):
            w = int(v.get("width") or DEFAULT_SLICER_WIDTH)
            p = {"x": x, "y": g["slicer_y"], "width": w, "height": g["slicer_h"]}
            x += w + g["slicer_gap"]
            if x - g["slicer_gap"] > g["content_right"] + 12:
                raise WriteError("the slicer row is wider than the page: reduce the slicer widths")
        elif slot.startswith("card:"):
            if slot not in card_slots:
                raise WriteError("unknown slot %s (card:1..%d)" % (slot, len(card_slots)))
            c = card_slots[slot]
            p = {"x": c["x"], "y": c["y"], "width": c["width"], "height": c["height"]}
        elif slot in ("main-left", "main-right", "bottom", "table-full"):
            s = slots[slot]
            p = {"x": s["x"], "y": s["y"], "width": s["width"], "height": s["height"]}
            if slot == "main-left" and not has_right:
                p["width"] = g["content_right"] - g["content_left"]
        else:
            raise WriteError("visual \"%s\": unknown slot \"%s\" (slicer:n, card:n, main-left, main-right, bottom, table-full)"
                             % (v.get("name"), slot))
        band = band_of(vtype)
        p["z"] = Z_BASE[band] + counters[band]
        counters[band] += 1
        pos[v.get("name")] = p
    return pos


def _slot_rank(slot):
    if slot.startswith("slicer:"):
        return (0, int(slot.split(":")[1] or 0))
    if slot.startswith("card:"):
        return (1, int(slot.split(":")[1] or 0))
    return (2, {"main-left": 0, "table-full": 0, "main-right": 1, "bottom": 2}.get(slot, 9))


def page_prefix(folder):
    m = pm.STRUCTURED_PAGE.match(folder)
    return "d%s_" % m.group(1) if m else ""


def cmd_add_visual(ctx, args):
    spec = read_spec(args.spec)
    page = find_page(ctx, args.page)
    structured_or_allowed(page["folder"], args.allow_legacy)
    visuals = spec.get("visuals") or []
    wanted = [v for v in visuals if not args.name or v.get("name") == args.name]
    if not wanted:
        raise WriteError("no visual named \"%s\" in the spec" % args.name if args.name else "the spec has no visuals")
    positions = slot_positions(ctx, visuals)
    prefix = page_prefix(page["folder"])
    existing = {v["folder"] for v in page["visuals"]}
    vdir = os.path.join(pages_dir(ctx), page["folder"], "visuals")
    # validate all before writing any
    built = []
    for v in wanted:
        name = prefix + (v.get("name") or "")
        if not check_pbip.NAME_OK.match(name):
            raise WriteError("visual name \"%s\" may only contain letters, digits, _ and - (max 50)" % name)
        if name in existing and not args.replace:
            raise WriteError("visual %s already exists on page %s (pass --replace to rewrite it)" % (name, page["folder"]))
        built.append((name, visual_json(ctx, name, v, positions[v.get("name")])))
    for name, vj in built:
        os.makedirs(os.path.join(vdir, name), exist_ok=True)
        write_json(os.path.join(vdir, name, "visual.json"), vj)
        p = vj["position"]
        out({"ok": True, "visual": name, "page": page["folder"], "type": vj["visual"]["visualType"],
             "position": [p["x"], p["y"], p["width"], p["height"]], "z": p["z"]})
    return 0


def cmd_set_fields(ctx, args):
    spec = read_spec(args.spec)
    page = find_page(ctx, args.page)
    structured_or_allowed(page["folder"], args.allow_legacy)
    vis = find_visual(page, args.visual)
    item = next((v for v in (spec.get("visuals") or []) if v.get("name") in (args.name, vis["folder"])), None)
    if not item:
        raise WriteError("no visual named \"%s\" in the spec" % args.name)
    vj = vis["json"]
    if not vj:
        raise WriteError("visual.json is not valid JSON: %s" % vis["error"])
    vtype = pm.visual_type(vj)
    vj["visual"]["query"] = build_query(ctx, item.get("fields") or [], vtype)
    vj["visual"].pop("sortDefinition", None)
    if item.get("title"):
        vj["visual"].setdefault("visualContainerObjects", {}).update(title_block(item["title"], vtype))
    if vtype == "slicer" and ("default" in item or "singleSelect" in item):
        vj["visual"]["objects"] = slicer_objects(item, item["fields"][0])
    write_json(vis["file"], vj)
    out({"ok": True, "visual": vis["folder"], "page": page["folder"], "fields": len(item.get("fields") or [])})
    return 0


def cmd_set_position(ctx, args):
    page = find_page(ctx, args.page)
    structured_or_allowed(page["folder"], args.allow_legacy)
    vis = find_visual(page, args.visual)
    vj = vis["json"]
    if not vj:
        raise WriteError("visual.json is not valid JSON: %s" % vis["error"])
    pw, ph = (page["json"] or {}).get("width", ctx["cfg"]["page"]["width"]), (page["json"] or {}).get("height", ctx["cfg"]["page"]["height"])
    if args.x < 0 or args.y < 0 or args.x + args.w > pw or args.y + args.h > ph or args.w <= 0 or args.h <= 0:
        raise WriteError("position outside the %dx%d page" % (pw, ph))
    pos = vj.setdefault("position", {})
    pos.update({"x": args.x, "y": args.y, "width": args.w, "height": args.h})
    if args.z is not None:
        pos["z"] = pos["tabOrder"] = args.z
    write_json(vis["file"], vj)
    out({"ok": True, "visual": vis["folder"], "position": [args.x, args.y, args.w, args.h], "z": pos.get("z")})
    return 0


def cmd_apply_layout(ctx, args):
    page = find_page(ctx, args.page)
    if not pm.is_structured(page["folder"]):
        raise WriteError("page %s is a legacy page: its layout is never changed" % page["folder"])
    slots = pm.grid_slots(ctx["cfg"])
    g = ctx["cfg"]["grid"]
    items = []
    for vis in page["visuals"]:
        vj = vis["json"]
        if not vj or pm.visual_type(vj) == "visualGroup":
            continue
        p = pm.position(vj)
        items.append({"vis": vis, "band": band_of(pm.visual_type(vj)), "x": p["x"] or 0, "y": p["y"] or 0,
                      "w": p["width"] or 0, "h": p["height"] or 0})
    changes = []

    def place(it, x, y, w, h, z):
        p = it["vis"]["json"]["position"]
        new = {"x": int(round(x)), "y": int(round(y)), "width": int(round(w)), "height": int(round(h)), "z": z, "tabOrder": z}
        if any(p.get(k) != v for k, v in new.items()):
            p.update(new)
            write_json(it["vis"]["file"], it["vis"]["json"])
            changes.append({"visual": it["vis"]["folder"], "position": [new["x"], new["y"], new["width"], new["height"]], "z": z})

    slicers = sorted((i for i in items if i["band"] == "slicer"), key=lambda i: (round(i["y"] / 20.0), i["x"]))
    x = g["slicer_x"]
    for n, it in enumerate(slicers):
        w = it["w"] or DEFAULT_SLICER_WIDTH
        place(it, x, g["slicer_y"], w, g["slicer_h"], Z_BASE["slicer"] + n)
        x += w + g["slicer_gap"]
    cards = sorted((i for i in items if i["band"] == "card"), key=lambda i: (round(i["y"] / 20.0), i["x"]))
    card_slots = slots["cards5"] if len(cards) >= 5 else slots["cards4"]
    notes = []
    for n, it in enumerate(cards):
        if n < len(card_slots):
            c = card_slots[n]
            place(it, c["x"], c["y"], c["width"], c["height"], Z_BASE["card"] + n)
        else:
            notes.append("%s: more than %d cards, left where it is" % (it["vis"]["folder"], len(card_slots)))
    content = sorted((i for i in items if i["band"] == "content"), key=lambda i: (round(i["y"] / 20.0), i["x"]))
    full_w = g["content_right"] - g["content_left"]
    plan = {1: ["table-full"], 2: ["main-left-full", "bottom"], 3: ["main-left", "main-right", "bottom"]}.get(len(content))
    if plan:
        for n, (it, slot) in enumerate(zip(content, plan)):
            if slot == "main-left-full":
                s = dict(slots["main-left"], width=full_w)
            else:
                s = slots[slot]
            place(it, s["x"], s["y"], s["width"], s["height"], Z_BASE["content"] + n)
    else:
        for n, it in enumerate(content):   # more than 3: keep the positions, fix the order only
            place(it, it["x"], it["y"], it["w"], it["h"], Z_BASE["content"] + n)
        if len(content) > 3:
            notes.append("%d charts/tables: positions kept (the grid has 3 content slots), z/tabOrder renumbered" % len(content))
    out({"ok": True, "page": page["folder"], "changed": changes, "notes": notes,
         "counts": {"slicers": len(slicers), "cards": len(cards), "content": len(content)}})
    return 0


# --------------------------------------------------------------------------- main

def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Write measures, pages and visuals into a Power BI project.")
    ap.add_argument("project")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add-measure")
    p.add_argument("--spec", required=True)
    p.add_argument("--name")
    p = sub.add_parser("set-measure")
    p.add_argument("name")
    p.add_argument("--dax", help="file holding the new DAX, or the DAX itself")
    p.add_argument("--format")
    p.add_argument("--folder")
    p.add_argument("--description")
    p.add_argument("--hidden")
    p = sub.add_parser("add-page")
    p.add_argument("--spec", required=True)
    p = sub.add_parser("add-visual")
    p.add_argument("--spec", required=True)
    p.add_argument("--page", required=True)
    p.add_argument("--name")
    p.add_argument("--replace", action="store_true")
    p.add_argument("--allow-legacy", action="store_true")
    p = sub.add_parser("set-fields")
    p.add_argument("page")
    p.add_argument("visual")
    p.add_argument("--spec", required=True)
    p.add_argument("--name")
    p.add_argument("--allow-legacy", action="store_true")
    p = sub.add_parser("set-position")
    p.add_argument("page")
    p.add_argument("visual")
    for k in ("x", "y", "w", "h"):
        p.add_argument(k, type=int)
    p.add_argument("--z", type=int)
    p.add_argument("--allow-legacy", action="store_true")
    p = sub.add_parser("apply-layout")
    p.add_argument("page")
    args = ap.parse_args()
    try:
        ctx = load(args.project)
        fn = {"add-measure": cmd_add_measure, "set-measure": cmd_set_measure, "add-page": cmd_add_page,
              "add-visual": cmd_add_visual, "set-fields": cmd_set_fields, "set-position": cmd_set_position,
              "apply-layout": cmd_apply_layout}[args.cmd]
        return fn(ctx, args)
    except pm.ProjectError as e:
        out({"ok": False, "error": str(e)})
        return 2
    except WriteError as e:
        out({"ok": False, "error": str(e)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
