"""Paths, persisted settings and auto-detection."""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import QSettings

from app import APP_ID


def app_dir() -> Path:
    """Folder of the exe when frozen, otherwise the launcher source folder."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Folder holding bundled resources (web/, assets/)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", app_dir()))
    return Path(__file__).resolve().parent.parent


def web_dir() -> Path:
    if getattr(sys, "frozen", False):
        return resource_dir() / "web"
    return Path(__file__).resolve().parent / "web"


def icon_path() -> Path:
    return resource_dir() / "assets" / "icon.png"


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    d = Path(base) / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- built-in agents kit ----------
# The kit (.claude, CLAUDE.md, tools, docs = generic layout/TMDL rules and templates copied into each project at
# onboarding, python = embedded Python for the tools) is bundled inside the exe and installed to %APPDATA%\gen_bi,
# which is the folder Claude runs in. It is checked at every start and restored when changed.
KIT_ITEMS = (".claude", "CLAUDE.md", "tools", "docs", "python")


def bundled_kit() -> Path:
    if getattr(sys, "frozen", False):
        return resource_dir() / "kit"
    return Path(__file__).resolve().parent.parent / "kit"


def kit_home() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "gen_bi"


def _kit_files(root: Path):
    for item in KIT_ITEMS:
        p = root / item
        if p.is_file():
            yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    yield f


def kit_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in _kit_files(root):
        h.update(f.relative_to(root).as_posix().encode())
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _force_remove(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def install_kit(force: bool = False) -> tuple[str, str]:
    """Installs/repairs the bundled kit. Returns (path of .claude or "", short version or error)."""
    src = bundled_kit()
    if not (src / ".claude").is_dir():
        return "", "no built-in agents in this build"
    dst = kit_home()
    want = kit_hash(src)
    try:
        if force or not (dst / ".claude").is_dir() or kit_hash(dst) != want:
            dst.mkdir(parents=True, exist_ok=True)
            for item in KIT_ITEMS:
                p = dst / item
                if p.is_dir():
                    shutil.rmtree(p, onexc=_force_remove)
                elif p.exists():
                    os.chmod(p, stat.S_IWRITE)
                    p.unlink()
                s = src / item
                if s.is_dir():
                    shutil.copytree(s, p, ignore=shutil.ignore_patterns("__pycache__"))
                elif s.is_file():
                    shutil.copy2(s, p)
            for f in _kit_files(dst):
                os.chmod(f, stat.S_IREAD)
            subprocess.run(["attrib", "+H", str(dst)], capture_output=True, creationflags=0x08000000)
    except OSError as e:
        return "", f"could not install the agents: {e}"
    return str(dst / ".claude"), want[:8]


# Optional file next to the exe, for settings decided before shipping, e.g. {"tray_only": true}.
# A value in this file wins over the same setting changed in the app (the app then shows it as locked).
SETTINGS_FILE = "PBI_Assistant.settings.json"


def file_settings() -> dict:
    try:
        data = json.loads((app_dir() / SETTINGS_FILE).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


MAX_RECENT = 20


def recent_projects(settings) -> list[str]:
    """Project folders used before (helps to recognise a report opened from inside Power BI Desktop)."""
    try:
        data = json.loads(settings.get("recent_projects") or "[]")
        return [str(p) for p in data if isinstance(p, str)] if isinstance(data, list) else []
    except ValueError:
        return []


def remember_project(settings, project: str):
    if not find_pbip(project):
        return
    items = [p for p in recent_projects(settings) if p.lower() != project.lower()]
    settings.set("recent_projects", json.dumps([project] + items[:MAX_RECENT - 1]))


class Settings:
    def __init__(self):
        self._s = QSettings(APP_ID, APP_ID)

    def get(self, key: str) -> str:
        v = self._s.value(key, "")
        return str(v) if v else ""

    def set(self, key: str, value: str):
        self._s.setValue(key, value)
        self._s.sync()


# ---------- validation / detection ----------

def is_claude_exe(path: str) -> bool:
    return bool(path) and Path(path).is_file() and Path(path).name.lower().startswith("claude")


def detect_claude_exe() -> str:
    candidates = [app_dir() / "claude.exe"]
    found = shutil.which("claude")
    if found:
        candidates.append(Path(found))
    candidates.append(Path.home() / ".local" / "bin" / "claude.exe")
    for c in candidates:
        if c.is_file():
            return str(c)
    return ""


def is_claude_dir(path: str) -> bool:
    if not path:
        return False
    p = Path(path)
    return p.is_dir() and p.name == ".claude" and ((p / "commands").is_dir() or (p / "agents").is_dir())


def detect_claude_dir() -> str:
    c = app_dir() / ".claude"
    return str(c) if is_claude_dir(str(c)) else ""


def project_onboarded(project: str) -> bool:
    """Has the project been analysed by the agents? True when docs/pbi_project.json was written for its .pbip file
    and carries the `onboarded` date set by tools/onboard_pbip.py --finish (the same test the kit makes)."""
    pbip = find_pbip(project)
    if not pbip:
        return False
    try:
        data = json.loads((Path(project) / "docs" / "pbi_project.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("onboarded")) and data.get("pbip") == pbip


ONBOARD = "onboard"


def commands_for(claude_dir: str, onboarded: bool) -> list[dict]:
    """The request types to offer: only Onboard on a project that was never analysed, everything else afterwards."""
    cmds = read_commands(claude_dir)
    return [c for c in cmds if (c["name"] == ONBOARD) != onboarded]


def find_pbip(project: str) -> str:
    if not project or not Path(project).is_dir():
        return ""
    files = sorted(Path(project).glob("*.pbip"))
    return files[0].name if files else ""


# ---------- commands ----------

_FM = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)

# Only these modes are shown to users, in this order, with a plain explanation (same modes as the report panel).
# "ask" is a plain question: no /command, always available.
ASK = "ask"
FEATURED = {
    ASK: {
        "label": "Question",
        "icon": "ask",
        "explain": ("Ask about the tables, measures, pages and visuals of the project. "
                    "Claude answers and changes nothing."),
        "example": "Which measures use the Sales table?",
    },
    "newdashboard": {
        "label": "New dashboard",
        "icon": "plus",
        "explain": ("Describe the page you want in plain words: which figures, charts, tables and filters. "
                    "Claude checks that the data exists, makes a backup, builds the new page in the report "
                    "and verifies it. Add a page title after a | if you want one."),
        "example": "Sales and bookings by region and month, with a filter on year and customer | Sales overview",
    },
    "update": {
        "label": "Update dashboard",
        "icon": "edit",
        "explain": ("Name the page, chart or measure, then after a | say what should change. Claude makes a "
                    "backup, applies the change and verifies the report."),
        "example": "Sales overview | add a slicer on product and show the amounts in k€",
    },
    "check": {
        "label": "Check",
        "icon": "check",
        "explain": ("Runs the offline checks on the report: model syntax, references, pages and layout. "
                    "Optionally give a backup folder to compare with. Changes nothing."),
        "example": "(nothing, or a backup folder)",
        "emptyOk": True,
    },
    "onboard": {
        "label": "Onboard",
        "icon": "search",
        "explain": ("First-time analysis of the project: Claude reads the model and the report and writes the "
                    "documentation the other requests rely on (docs folder only). Runs by itself before the first "
                    "request; use it to redo the analysis of a project that is not documented yet."),
        "example": "(nothing)",
        "emptyOk": True,
    },
}


def mode_of(text: str) -> str:
    """Request type of a message: the featured /command it starts with, otherwise a question."""
    m = re.match(r"\s*/(\S+)", text or "")
    return m.group(1) if m and m.group(1) in FEATURED else ASK


def read_commands(claude_dir: str) -> list[dict]:
    """The featured /commands found in the .claude folder, with their texts."""
    out = []
    if not is_claude_dir(claude_dir):
        return out
    for name, info in FEATURED.items():
        if name == ASK:
            out.append({"name": name, "description": "", "hint": "", **info})
            continue
        f = Path(claude_dir) / "commands" / f"{name}.md"
        if not f.is_file():
            continue
        desc, hint = "", ""
        try:
            m = _FM.match(f.read_text(encoding="utf-8", errors="replace"))
            if m:
                for line in m.group(1).splitlines():
                    k, _, v = line.partition(":")
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k == "description":
                        desc = v
                    elif k == "argument-hint":
                        hint = v
        except OSError:
            pass
        out.append({"name": name, "description": desc, "hint": hint, **info})
    return out
