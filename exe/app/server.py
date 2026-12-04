"""Local HTTP server for the PBI Assistant panel placed inside Power BI reports.

- Listens on 127.0.0.1 only, and answers only Power BI Desktop running in this Windows session: the program on the
  other end of each connection must be PBIDesktop.exe or one of its child processes (the WebView2 that runs report
  visuals). Browsers and other programs are refused, so a web page cannot drive Claude on the user's projects.
- Requests run exactly like the chat window: claude.exe -p with the built-in agents and the same rules.
- One request at a time, shared with the chat window (both edit the same project files).

API (JSON):
  GET  /api/health                     is the app running? (no caller check, so the panel can tell "not running")
  GET  /api/status?project=&q=         project (given, or detected from Power BI Desktop), readiness, busy
  POST /api/pick-folder {start?}       shows a folder window in the app -> {path, pbip, error} or {cancelled}
  GET  /api/providers                  AI providers usable from the panel and their models (never a key)
  POST /api/ask   {text, conversation?, project?, fields?, queries?, provider?, model?}  -> {job, conversation, pbip}
  GET  /api/jobs/<id>?v=<version>      waits up to ~8 s for a change, then returns the job snapshot
  POST /api/jobs/<id>/stop
"""
import json
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PyQt6.QtCore import QObject, pyqtSignal

from app import APP_NAME, VERSION, config, pbi_detect, usage, winproc
from app.bridge import _markdown
from app.engine.run import kill_tree, start_process
from app.providers import PROVIDERS
from app.stream_parser import StreamParser

HOST = "127.0.0.1"
PORT = 47815
MAX_BODY = 64 * 1024
MAX_TEXT = 8000
MAX_JOBS = 20
LONG_POLL = 8.0
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
PICK_TIMEOUT = 600.0     # seconds the folder window may stay open

PANEL_NOTE = (
    " The request comes from the PBI Assistant panel placed inside the Power BI report, which is open in Power BI "
    "Desktop while you work. Answer briefly: the panel is small. Power BI Desktop does not reload files changed on "
    "disk, so after any change to the project files end your answer by telling the user to close the report in Power "
    "BI Desktop WITHOUT saving (saving would overwrite your changes) and to open it again."
)


def _tok(u: dict) -> dict:
    """Input (cache included) and output tokens of an app.usage row or summary."""
    return {"input": u["input"] + u["cacheRead"] + u["cacheWrite"], "output": u["output"]}


class Job:
    """One request from the report panel, and what it has shown so far."""

    def __init__(self, conversation: str, project: str, provider: str, model: str, cost_known: bool):
        self.id = uuid.uuid4().hex[:12]
        self.conversation = conversation
        self.project = project
        self.provider = provider
        self.model = model
        self.cost_known = cost_known
        self.parser = StreamParser()
        self.items: list[tuple[str, str]] = []   # ("text", seg) | ("step", tool id), in display order
        self.texts: dict[str, str] = {}
        self.steps: dict[str, dict] = {}
        self.status = "Starting…"
        self.done = False
        self.ok = False
        self.stopped = False
        self.error = ""
        self.cost = 0.0
        self.usage: dict | None = None   # tokens and cost of this request (app.usage.summary)
        self.raw_usage: dict | None = None
        self.metered = None              # callable returning the router's meter (set by the server)
        self.roles: dict = {}            # what each agent role ran on
        self.chat: dict | None = None    # total of the conversation, set when the request ends
        self.session = None
        self.started = time.time()
        self.elapsed = 0.0
        self.version = 0
        self.proc: subprocess.Popen | None = None
        self.cond = threading.Condition()
        self._html: dict[str, tuple[str, str]] = {}  # seg -> (markdown, html) cache
        self._err_tail: list[str] = []
        self._had_result = False

    # called with self.cond held
    def apply(self, ev: dict):
        k = ev["kind"]
        if k == "text_start":
            self.items.append(("text", ev["seg"]))
            self.texts[ev["seg"]] = ""
        elif k == "text":
            self.texts[ev["seg"]] = ev["text"]
        elif k == "tool":
            parent = ev.get("parent")
            self.steps[ev["id"]] = {"label": ev["label"], "agent": ev["agent"], "state": "run", "sub": "", "detail": ""}
            if parent and parent in self.steps:
                self.steps[parent]["sub"] = ev["label"]
            elif not parent:
                self.items.append(("step", ev["id"]))
        elif k == "tool_result":
            s = self.steps.get(ev["id"])
            if s:
                s["state"] = "err" if ev["error"] else "ok"
                if ev["error"] and ev.get("detail"):
                    s["detail"] = ev["detail"].splitlines()[0][:200] if ev["detail"].strip() else ""
        elif k == "status":
            self.status = ev["text"]
        elif k == "init":
            self.session = ev["session"]
        elif k == "result":
            self._had_result = True
            self.session = ev.get("session") or self.session
            self.ok = ev["ok"]
            # claude.exe prices every model as Claude: other providers use the prices of the settings.
            self.raw_usage = ev.get("raw_usage") or {}
            if self.metered:
                self.raw_usage = {"modelUsage": self.metered()}
            self.usage = usage.summary(usage.run_usage(self.raw_usage, self.provider, self.cost_known, self.roles))
            self.cost = self.usage["cost"] or 0
            if not ev["ok"] and ev.get("text"):
                self.error = ev["text"][:500]

    def snapshot(self) -> dict:
        u = self.usage
        items = []
        for kind, key in self.items:
            if kind == "text":
                md = self.texts.get(key, "")
                if not md.strip():
                    continue
                cached = self._html.get(key)
                if not cached or cached[0] != md:
                    cached = (md, _markdown(md))
                    self._html[key] = cached
                items.append({"type": "text", "html": cached[1]})
            else:
                s = self.steps[key]
                items.append({"type": "step", "label": s["label"], "agent": s["agent"],
                              "state": s["state"], "sub": s["sub"] if s["state"] == "run" else "",
                              "detail": s.get("detail", "")})
        return {
            "job": self.id, "version": self.version, "done": self.done, "ok": self.ok,
            "stopped": self.stopped, "error": self.error, "status": self.status, "items": items,
            "cost": round(self.cost, 4), "provider": PROVIDERS[self.provider].label, "model": self.model,
            "tokens": _tok(u) if u else None,
            "chat": {**_tok(self.chat), "cost": self.chat["cost"], "runs": self.chat["runs"],
                     "unpriced": self.chat["unpriced"],
                     "models": [{"model": m["model"], "cost": m["cost"], **_tok(m)} for m in self.chat["models"]]}
            if self.chat else None,
            "elapsed": round((self.elapsed if self.done else time.time() - self.started), 1),
        }


class ReportServer(QObject):
    stateChanged = pyqtSignal()      # server started/stopped, a job started/ended
    jobFinished = pyqtSignal(bool)   # ok?
    pickRequested = pyqtSignal(str, str)   # request id, start folder: show a folder window in the app

    def __init__(self, bridge):
        super().__init__()
        self.bridge = bridge
        self.settings = bridge.settings      # main thread only
        self.httpd: ThreadingHTTPServer | None = None
        self.error = ""
        self.jobs: dict[str, Job] = {}
        self.sessions: dict[str, tuple[str, str, str, str]] = {}   # conversation -> (project, provider, model, session)
        self.usage: dict[str, usage.ChatUsage] = {}                # conversation -> tokens and cost so far
        self.active: Job | None = None
        self.lock = threading.Lock()
        self.refused = ""                    # last program refused (shown in Settings)
        self.picking: dict | None = None     # open folder window

    # ---------- lifecycle (main thread) ----------
    @property
    def enabled(self) -> bool:
        return self.settings.get("server_enabled") != "0"

    def start(self):
        if self.httpd:
            return
        try:
            self.httpd = ThreadingHTTPServer((HOST, PORT), _handler(self))
            self.httpd.daemon_threads = True
        except OSError as e:
            self.httpd = None
            self.error = (f"Port {PORT} is already used by another program, so the report panel cannot connect. "
                          f"({e.strerror or e})")
        else:
            self.error = ""
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.stateChanged.emit()

    def stop(self):
        self.stop_job()
        if self.httpd:
            httpd, self.httpd = self.httpd, None
            threading.Thread(target=lambda: (httpd.shutdown(), httpd.server_close()), daemon=True).start()
        self.stateChanged.emit()

    @property
    def busy(self) -> bool:
        return self.active is not None and not self.active.done

    def info(self) -> dict:
        return {
            "enabled": self.enabled, "running": self.httpd is not None, "error": self.error,
            "url": f"http://{HOST}:{PORT}", "busy": self.busy, "refused": self.refused,
            "visual": visual_file(),
        }

    def stop_job(self, job_id: str = ""):
        job = self.active
        if not job or job.done or (job_id and job.id != job_id) or not job.proc:
            return False
        job.stopped = True
        kill_tree(job.proc)
        return True

    # ---------- folder window (asked by a panel) ----------
    def pick_folder(self, start: str) -> tuple[int, dict]:
        """HTTP thread: shows a folder window in the app and waits for the user's choice."""
        with self.lock:
            if self.picking:
                return 409, {"error": "A folder window is already open in PBI Assistant."}
            req = {"id": uuid.uuid4().hex[:12], "cond": threading.Condition(), "path": None, "done": False}
            self.picking = req
        self.pickRequested.emit(req["id"], start or "")
        with req["cond"]:
            req["cond"].wait_for(lambda: req["done"], timeout=PICK_TIMEOUT)
        with self.lock:
            self.picking = None
        path = req["path"]
        if not path:
            return 200, {"cancelled": True}
        pbip = config.find_pbip(path)
        return 200, {"path": path, "pbip": pbip,
                     "error": "" if pbip else "This folder has no .pbip file: choose the folder that holds the "
                                              "report's .pbip file."}

    def resolve_pick(self, req_id: str, path: str):
        """Main thread: the folder window was closed (path empty when cancelled)."""
        req = self.picking
        if not req or req["id"] != req_id:
            return
        with req["cond"]:
            req["path"] = str(Path(path)) if path else ""
            req["done"] = True
            req["cond"].notify_all()

    # ---------- API (HTTP threads) ----------
    def resolve(self, wanted, queries=()) -> dict:
        """Which project this panel works on.
        1. the folder set in the panel; 2. the report open in Power BI Desktop (if several, the one whose tables
        match the fields placed in the panel); 3. the folder chosen in the app."""
        wanted = str(wanted or "").strip().strip('"')
        if wanted:
            p = Path(wanted)
            return {"project": str(p.parent if p.suffix.lower() == ".pbip" else p), "source": "panel",
                    "reports": [], "ambiguous": False}
        app_project = self.bridge.project or ""
        known = config.recent_projects(config.Settings()) + ([app_project] if app_project else [])
        reports = pbi_detect.open_reports(known)
        usable = [r for r in reports if r["pbip"]]
        chosen = usable[0] if len(usable) == 1 else None
        if len(usable) > 1:
            tables = {pbi_detect.table_of_query(q) for q in queries} - {""}
            if tables:
                matches = [r for r in usable if tables <= pbi_detect.tables_of(r["project"], r["pbip"])]
                chosen = matches[0] if len(matches) == 1 else None
        if chosen:
            return {"project": chosen["project"], "source": "detected", "reports": reports, "ambiguous": False}
        return {"project": app_project, "source": "app", "reports": reports, "ambiguous": len(usable) > 1}

    def choose_ai(self, provider="", model=None) -> tuple[str, str]:
        """The provider/model asked by the panel when usable, otherwise the app's choice. Keys never leave the app."""
        pm = self.bridge.providers
        provider = str(provider or "")
        if provider not in PROVIDERS or provider not in pm.configured():
            provider = pm.active()
        model = pm.model(provider) if model is None else str(model).strip()[:200]
        if any(c.isspace() for c in model):
            model = pm.model(provider)
        return provider, model

    def providers(self) -> dict:
        pm = self.bridge.providers
        out = []
        for pid in pm.configured():
            p = PROVIDERS[pid]
            models = pm.cached_models(pid) or (p.fetch_models("") if pid == "claude_sub" else [])
            out.append({"id": pid, "label": p.label, "model": pm.model(pid), "modelRequired": p.model_required,
                        "models": [{"id": m["id"], "label": m.get("label") or m["id"]} for m in models][:400],
                        "problem": self.bridge.provider_problem(pid, pm.model(pid))})
        return {"active": pm.active(), "providers": out}

    def status(self, wanted_project="", queries=(), provider="", model=None) -> dict:
        b = self.bridge
        where = self.resolve(wanted_project, queries)
        project = where["project"]
        pbip = config.find_pbip(project)
        hints = []   # every hint blocks requests: they would otherwise run on the wrong project or fail
        if where["ambiguous"]:
            hints.append("Several Power BI projects are open and this report was not recognised: click Browse… "
                         "to choose its folder (or place one of its fields in this panel).")
        elif where["source"] == "app" and where["reports"]:
            # Power BI Desktop is open but its report was not identified: never fall back to another project.
            hints.append("This report's project folder was not found (it may be a .pbix file, or opened from "
                         "inside Power BI): click Browse… to choose the folder that holds its .pbip file.")
        if not config.is_claude_exe(b.claude_exe):
            hints.append("claude.exe was not found: open PBI Assistant > Settings.")
        if not config.is_claude_dir(b.claude_dir):
            hints.append("The built-in agents are missing: open PBI Assistant > Settings > Repair.")
        pid, model = self.choose_ai(provider, model)
        problem = b.provider_problem(pid, model) if config.is_claude_exe(b.claude_exe) else ""
        if problem:
            hints.append(problem.replace("Settings", "PBI Assistant > Settings"))
        if not pbip and not hints:
            hints.append("No Power BI project found: click Browse… to choose this report's folder."
                         if not project else f"No .pbip file in {project}: click Browse… to choose the right folder.")
        return {
            "app": APP_NAME, "version": VERSION, "ready": bool(pbip) and not hints,
            "onboarded": config.project_onboarded(project) if pbip else False,
            "hints": hints, "project": project, "pbip": pbip, "source": where["source"],
            "reports": [r for r in where["reports"] if r["pbip"]], "ambiguous": where["ambiguous"],
            "busy": self.busy, "windowBusy": b.runner.running,
            "provider": pid, "providerLabel": PROVIDERS[pid].label, "model": model,
        }

    def ask(self, data: dict) -> tuple[int, dict]:
        text = str(data.get("text") or "").strip()[:MAX_TEXT]
        if not text:
            return 400, {"error": "Write a request first."}
        conversation = "".join(c for c in str(data.get("conversation") or "") if c.isalnum())[:40] or uuid.uuid4().hex[:12]
        queries = [str(q)[:300] for q in (data.get("queries") or []) if isinstance(q, str)][:30]
        st = self.status(data.get("project"), queries, data.get("provider"), data.get("model"))
        if not st["ready"]:
            return 409, {"error": " ".join(st["hints"])}
        fields = [str(f)[:200] for f in (data.get("fields") or []) if str(f).strip()][:30]
        prompt = text
        if fields:
            prompt += ("\n\nFields the user placed in the panel to give context (names only, no data):\n"
                       + "\n".join(f"- {f}" for f in fields))

        with self.lock:
            if self.busy:
                return 409, {"error": "A request from a report panel is already running. Wait until it finishes."}
            if self.bridge.runner.running:
                return 409, {"error": "The PBI Assistant window is running a request. Wait until it finishes."}
            project = st["project"]
            # A provider chosen in the panel wins over the action's setting (Settings > Models used).
            explicit = bool(data.get("provider"))
            pm = self.bridge.providers
            pid, model = pm.for_mode(config.mode_of(text), st["provider"], st["model"], explicit)
            if (pid, model) != (st["provider"], st["model"]):
                problem = self.bridge.provider_problem(pid, model) or pm.team_problem(pid, model)
                if problem:
                    return 409, {"error": problem}
            prev = self.sessions.get(conversation)
            # A conversation continues only on the same project and provider, and for non-Claude models the same model.
            session = (prev[3] if prev and prev[:2] == (project, pid) and pm.same_conversation(pid, prev[2], model)
                       else None)
            try:
                args, cwd, env, cost_known = self.bridge.run_setup(project, st["pbip"], session, pid, model,
                                                                   PANEL_NOTE)
            except Exception as e:  # noqa: BLE001
                return 500, {"error": f"Could not prepare the request: {e}"}
            job = Job(conversation, project, pid, model, cost_known)
            job.metered = pm.run_usage
            job.roles = dict(pm.current_roles)
            try:
                job.proc = start_process(args, cwd, env, prompt, lambda line: self._on_line(job, line),
                                         lambda line: self._on_err(job, line), lambda code: self._on_exit(job, code))
            except OSError as e:
                return 500, {"error": f"Could not start claude.exe: {e}"}
            self.active = job
            self.jobs[job.id] = job
            config.remember_project(config.Settings(), project)
            for old in list(self.jobs)[:-MAX_JOBS]:
                self.jobs.pop(old, None)
        self.stateChanged.emit()
        return 200, {"job": job.id, "conversation": conversation, "project": project, "pbip": st["pbip"],
                     "provider": pid, "model": model, "continued": bool(session)}

    # ---------- process callbacks (reader threads) ----------
    @staticmethod
    def _on_line(job: Job, line: str):
        evs = job.parser.feed(line)
        if not evs:
            return
        with job.cond:
            for ev in evs:
                job.apply(ev)
            job.version += 1
            job.cond.notify_all()

    @staticmethod
    def _on_err(job: Job, line: str):
        line = line.strip()
        if line:
            job._err_tail = (job._err_tail + [line[:300]])[-3:]

    def _on_exit(self, job: Job, code: int):
        with job.cond:
            job.done = True
            job.elapsed = time.time() - job.started
            if job.stopped:
                job.ok = False
                job.error = "Stopped."
            elif not job._had_result:
                job.ok = False
                job.error = job.error or (job._err_tail[-1] if job._err_tail else f"claude.exe ended with code {code}.")
            if job.session:
                self.sessions[job.conversation] = (job.project, job.provider, job.model, job.session)
            if job.raw_usage is not None:
                # Total of the panel's conversation (a new conversation in the panel starts a new total).
                cu = self.usage.pop(job.conversation, None) or usage.ChatUsage()
                cu.add(job.provider, PROVIDERS[job.provider].label, job.cost_known, job.raw_usage, job.roles)
                self.usage[job.conversation] = cu
                for old in list(self.usage)[:-MAX_JOBS]:
                    self.usage.pop(old, None)
                job.chat = cu.to_dict()
            job.version += 1
            job.cond.notify_all()
        self.stateChanged.emit()
        self.jobFinished.emit(job.ok)

    def poll(self, job_id: str, version: int) -> tuple[int, dict]:
        job = self.jobs.get(job_id)
        if not job:
            return 404, {"error": "Unknown request (PBI Assistant may have been restarted)."}
        with job.cond:
            if job.version == version and not job.done:
                job.cond.wait(LONG_POLL)
            return 200, job.snapshot()


def visual_file() -> str:
    """The report visual (.pbiviz) shipped next to the exe, or the one built from visual/ in development."""
    for folder in (config.app_dir(), config.app_dir() / "visual" / "dist"):
        found = sorted(folder.glob("*.pbiviz")) if folder.is_dir() else []
        if found:
            return str(found[-1])
    return ""


def _handler(srv: ReportServer):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PBIAssistant"
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")
            if self.headers.get("Access-Control-Request-Private-Network"):
                self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            # Refuses DNS-rebinding tricks: only direct calls to this PC's loopback address.
            return self.headers.get("Host", "") in ALLOWED_HOSTS

        def _caller_ok(self) -> bool:
            # One check per connection (a kept-alive connection always belongs to the same program).
            if getattr(self, "_caller", None) is None:
                if config.file_settings().get("panel_allow_any_program") is True:
                    self._caller = (True, "any program (allowed by the settings file)")
                else:
                    try:
                        self._caller = winproc.caller_in_power_bi(self.client_address[1], PORT)
                    except OSError:
                        self._caller = (False, "unknown program")
                if not self._caller[0]:
                    srv.refused = f"{self._caller[1]} at {time.strftime('%H:%M:%S')}"
                    srv.stateChanged.emit()
            return self._caller[0]

        def _guard(self) -> bool:
            if not self._host_ok():
                self._send(403, {"error": "Forbidden host."})
                return False
            if not self._caller_ok():
                self._send(403, {"error": "PBI Assistant answers only Power BI Desktop on this PC "
                                          f"(this request came from {self._caller[1]})."})
                return False
            return True

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/api/health":
                if not self._host_ok():
                    return self._send(403, {"error": "Forbidden host."})
                return self._send(200, {"ok": True, "app": APP_NAME, "version": VERSION})
            if not self._guard():
                return
            q = parse_qs(u.query)
            if u.path == "/api/status":
                return self._send(200, srv.status((q.get("project") or [""])[0], (q.get("q") or [])[:30],
                                                  (q.get("provider") or [""])[0], (q.get("model") or [None])[0]))
            if u.path == "/api/providers":
                return self._send(200, srv.providers())
            if u.path.startswith("/api/jobs/"):
                try:
                    version = int((q.get("v") or ["-1"])[0])
                except ValueError:
                    version = -1
                return self._send(*srv.poll(u.path.rsplit("/", 1)[-1], version))
            self._send(404, {"error": "Not found."})

        def do_POST(self):
            u = urlparse(self.path)
            # Always read the whole body first: the connection is kept open for the next request.
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self.close_connection = True
                return self._send(413, {"error": "Request too large."})
            raw = self.rfile.read(n) if n else b""
            if not self._guard():
                return
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "JSON expected."})
            try:
                data = json.loads(raw or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": "Invalid JSON."})
            if u.path == "/api/ask":
                return self._send(*srv.ask(data))
            if u.path == "/api/pick-folder":
                return self._send(*srv.pick_folder(str(data.get("start") or "")[:500]))
            if u.path.startswith("/api/jobs/") and u.path.endswith("/stop"):
                job_id = u.path[len("/api/jobs/"):-len("/stop")]
                return self._send(200, {"stopped": srv.stop_job(job_id)})
            self._send(404, {"error": "Not found."})

    return Handler
