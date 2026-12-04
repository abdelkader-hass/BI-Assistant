"""Finds the Power BI projects (.pbip) open in Power BI Desktop right now.

Power BI Desktop does not tell a visual which file it shows, so the app looks at the running PBIDesktop.exe:
- its command line holds the full path when the report was opened from the file (double-click, Windows recent list);
- otherwise its window title gives the file name, matched against projects the app already knows.
"""
import re
import threading
import time
from pathlib import Path

from app import winproc

CACHE_SECONDS = 3.0

_FILE_ARG = re.compile(r'"([^"]+\.pbi[px])"|(\S+\.pbi[px])', re.I)
_lock = threading.Lock()
_cache: tuple[float, list[dict]] = (0.0, [])


def _desktops() -> list[dict]:
    """[{pid, cmd, titles}] for every running Power BI Desktop."""
    try:
        pids = {pid for pid, (_, exe) in winproc.processes().items() if exe.lower() == "pbidesktop.exe"}
        titles = winproc.window_titles(pids) if pids else {}
        return [{"pid": pid, "cmd": winproc.command_line(pid), "titles": titles.get(pid, [])} for pid in sorted(pids)]
    except OSError:
        return []


def _stem(title: str) -> str:
    t = re.sub(r"\s+-\s+Power BI Desktop$", "", (title or "").strip(), flags=re.I)
    return t.strip(" *")


def open_reports(known_projects: list[str]) -> list[dict]:
    """Open reports: [{project, pbip, title, how}] where how is "command line" or "window title".
    A report that cannot be found, or that is a .pbix file, is listed with pbip ""."""
    global _cache
    with _lock:
        if time.time() - _cache[0] < CACHE_SECONDS:
            desktops = _cache[1]
        else:
            desktops = _desktops()
            _cache = (time.time(), desktops)

    out, seen = [], set()
    for d in desktops:
        titles = [s for s in (_stem(t) for t in d["titles"]) if s and s.lower() != "power bi desktop"]
        title = titles[0] if titles else ""
        m = _FILE_ARG.search(d["cmd"] or "")
        path = Path(m.group(1) or m.group(2)) if m else None
        item = None
        if path and path.suffix.lower() == ".pbip" and path.is_file():
            # The command line is the file opened at start: trust it only if the window still shows that file.
            if not titles or any(t.lower() == path.stem.lower() for t in titles):
                item = {"project": str(path.parent), "pbip": path.name, "title": path.stem, "how": "command line"}
        if not item and titles:
            for folder in known_projects + ([str(path.parent)] if path else []):
                f = Path(folder)
                for pbip in (sorted(f.glob("*.pbip")) if f.is_dir() else []):
                    if any(pbip.stem.lower() == t.lower() for t in titles):
                        item = {"project": str(f), "pbip": pbip.name, "title": pbip.stem, "how": "window title"}
                        break
                if item:
                    break
        if not item:
            if not (title or path):
                continue
            item = {"project": "", "pbip": "", "title": title or path.stem, "how": "not found"}
        key = (item["project"].lower(), item["pbip"].lower(), item["title"].lower())
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def tables_of(project: str, pbip: str) -> set[str]:
    """Table names of a PBIP project (from its TMDL file names), lower case."""
    model = Path(project) / (Path(pbip).stem + ".SemanticModel") / "definition" / "tables"
    return {f.stem.lower() for f in model.glob("*.tmdl")} if model.is_dir() else set()


def table_of_query(query_name: str) -> str:
    """'Sum(Sales.Amount)' or 'Sales.Amount' -> 'sales'."""
    q = query_name or ""
    m = re.search(r"\(([^()]*)\)\s*$", q)
    inner = m.group(1) if m else q
    return inner.split(".", 1)[0].strip().strip("'").lower() if "." in inner else ""
