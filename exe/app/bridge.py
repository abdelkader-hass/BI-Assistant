"""Object exposed to the web UI through QWebChannel."""
import base64
import copy
import re
import json
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import markdown as md_lib
from PyQt6.QtCore import QBuffer, QIODevice, QObject, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QFileDialog

from app import VERSION, config, usage
from app.engine.run import prepare_run
from app.providers import PROVIDERS, ProviderError, ProviderManager
from app.runner import ClaudeRunner
from app.stream_parser import StreamParser

MAX_IMAGES = 4
CLOSE_MODES = ["ask", "background", "quit"]
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


_RESULT_LINE = re.compile(r"\n?`?RESULT: \{.*\}`?\s*$", re.S)


def strip_result(text: str) -> str:
    """Drops the machine-style `RESULT: {...}` line an older kit put at the end of its answers."""
    return _RESULT_LINE.sub("", text or "")


def _markdown(text: str) -> str:
    text = strip_result(text)
    m = md_lib.Markdown(extensions=["fenced_code", "tables", "sane_lists", "nl2br"])
    # Never let raw HTML from the model through: it is shown escaped instead.
    m.preprocessors.deregister("html_block")
    m.inlinePatterns.deregister("html")
    return m.convert(text)


def _thumb(path: str) -> str:
    img = QImage(path)
    if img.isNull():
        return ""
    img = img.scaled(220, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(bytes(buf.data())).decode()


class Bridge(QObject):
    stateChanged = pyqtSignal(str)
    uiEvent = pyqtSignal(str)
    imagesChanged = pyqtSignal(str)
    askClose = pyqtSignal(bool)        # True when a request is running
    trayModeChanged = pyqtSignal(bool) # tray-only mode switched on/off in Settings
    runFinished = pyqtSignal(bool)     # for the tray notification (ok?)
    authChanged = pyqtSignal(str)      # json: result of `claude auth status`
    _authResult = pyqtSignal(str)      # internal: worker thread -> main thread
    _asyncDone = pyqtSignal(str)       # internal: worker thread -> main thread (json event or "")

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.settings = config.Settings()
        self.providers = ProviderManager()
        self.claude_exe = self.settings.get("claude_exe")
        if not config.is_claude_exe(self.claude_exe):
            self.claude_exe = config.detect_claude_exe()
        # Built-in agents: installed (or repaired) in %APPDATA%\gen_bi at every start.
        self.claude_dir, self.kit_version = config.install_kit()
        self.project = self.settings.get("project")
        config.remember_project(self.settings, self.project or "")
        self.session: str | None = None
        self.session_tag: tuple[str, str] | None = None   # (provider, model) that created the session
        self.cost_known = True
        self.run_pid = ""                # provider of the running request
        self.usage = usage.ChatUsage()   # tokens and cost of this chat
        self.chat_id = uuid.uuid4().hex[:12]
        self.delete_attachments(all_chats=True)  # leftovers of a previous run that did not quit cleanly
        self.images: list[dict] = []
        self.parser = StreamParser()
        self.started_at = 0.0
        self.got_result = False
        self.pending_usage = None        # (provider, usage) of the run in progress, committed when it ends
        self._err_tail: list[str] = []

        self.runner = ClaudeRunner()
        self.runner.line.connect(self._on_line)
        self.runner.errline.connect(self._on_err)
        self.runner.finished.connect(self._on_finished)

        self._dirty: dict[str, str] = {}
        self._flush = QTimer(self)
        self._flush.setInterval(120)
        self._flush.timeout.connect(self._flush_text)
        self._flush.start()

        self.close_handler = None  # set by main window: callable(choice)
        self.server = None         # set by main window: app.server.ReportServer
        self.auth: dict = {"checking": True}
        self._authResult.connect(self._on_auth)
        self._asyncDone.connect(self._on_async)
        self.check_auth()
        pid = self.providers.active()
        if pid != "claude_sub":
            self._in_background(lambda: self._load_models(pid, False))

    # ---------- provider helpers (also used by the report server, from HTTP threads) ----------
    def provider_problem(self, pid: str, model: str) -> str:
        return self.providers.problem(pid, model, self.auth)

    def run_setup(self, project: str, pbip: str, session: str | None, pid: str, model: str,
                  extra_note: str = "", extra_dirs: list[str] | None = None) -> tuple[list[str], str, dict, bool]:
        """(args, cwd, env, cost known?) of one run with the given provider and model."""
        provider_env, model_arg, cost_known = self.providers.run_config(pid, model)
        s = config.Settings()
        budget = s.get("max_budget") if cost_known else ""
        args, cwd, env = prepare_run(self.claude_exe, self.claude_dir, project, pbip, session, provider_env,
                                     model=model_arg, max_budget=budget, extra_note=extra_note,
                                     extra_dirs=extra_dirs, backup=s.get("auto_backup") != "0")
        return args, cwd, env, cost_known

    # ---------- state ----------
    def _state(self) -> dict:
        pbip = config.find_pbip(self.project)
        exe_ok = config.is_claude_exe(self.claude_exe)
        dir_ok = config.is_claude_dir(self.claude_dir)
        pid = self.providers.active()
        model = self.providers.model(pid)
        problem = (self.provider_problem(pid, model) or self.providers.team_problem(pid, model)) if exe_ok else ""
        hints = []
        if not exe_ok:
            hints.append("Select claude.exe (put it next to PBI_Assistant.exe to detect it automatically).")
        if not dir_ok:
            hints.append(f"The built-in agents are not available ({self.kit_version}). Use Settings > Repair.")
        if problem:
            hints.append(problem)
        if not pbip:
            hints.append("Select a Power BI project folder (it must contain a .pbip file).")
        tray_on, tray_locked = self.tray_only()
        return {
            "claudeExe": self.claude_exe, "claudeExeOk": exe_ok,
            "claudeDirOk": dir_ok, "kitVersion": self.kit_version,
            "project": self.project, "pbip": pbip, "projectOk": bool(pbip),
            "onboarded": config.project_onboarded(self.project) if pbip else False,
            "commandsAll": config.read_commands(self.claude_dir) if dir_ok else [],   # every request type (settings)
            "commands": config.commands_for(self.claude_dir, config.project_onboarded(self.project)) if dir_ok and pbip
            else [],
            "running": self.runner.running, "session": self.session, "usage": self.usage.to_dict(),
            "ready": exe_ok and dir_ok and bool(pbip) and not problem, "hints": hints,
            "maxImages": MAX_IMAGES,
            "auth": self.auth,
            "ai": {"provider": pid, "label": PROVIDERS[pid].label, "model": model, "problem": problem,
                   "providers": self.providers.describe(), "used": self.providers.describe_models(pid, model)},
            "settings": self._settings_dict(),
            "server": self.server.info() if self.server else None,
            "trayOnly": tray_on, "trayOnlyLocked": tray_locked,
            "settingsFile": config.SETTINGS_FILE,
        }

    def tray_only(self) -> tuple[bool, bool]:
        """(tray-only mode on?, set by the settings file so it cannot be changed in the app?)"""
        f = config.file_settings()
        if "tray_only" in f:
            return bool(f["tray_only"]), True
        return self.settings.get("tray_only") == "1", False

    def push_state(self):
        self.stateChanged.emit(json.dumps(self._state()))

    def _emit(self, ev: dict):
        self.uiEvent.emit(json.dumps(ev))

    @pyqtSlot(result=str)
    def getState(self) -> str:
        return json.dumps(self._state())

    # ---------- pickers ----------
    @pyqtSlot()
    def pickClaudeExe(self):
        if self.runner.running:
            return
        start = str(Path(self.claude_exe).parent) if self.claude_exe else str(config.app_dir())
        path, _ = QFileDialog.getOpenFileName(self.window, "Select claude.exe", start, "claude.exe (claude*.exe);;Programs (*.exe)")
        if path:
            self.claude_exe = str(Path(path))
            self.settings.set("claude_exe", self.claude_exe)
            self.check_auth()
        self.push_state()

    @pyqtSlot()
    def pickProject(self):
        if self.runner.running:
            return
        start = self.project or str(config.app_dir())
        path = QFileDialog.getExistingDirectory(self.window, "Select the Power BI project folder (with the .pbip file)", start)
        if path:
            self.project = str(Path(path))
            self.settings.set("project", self.project)
            config.remember_project(self.settings, self.project)
            self._reset_chat()
        self.push_state()

    # ---------- chat ----------
    def delete_attachments(self, all_chats: bool = False):
        """Delete the attached images of the current chat (or of every chat)."""
        root = config.data_dir() / "attachments"
        target = root if all_chats else root / self.chat_id
        shutil.rmtree(target, ignore_errors=True)

    def _reset_chat(self):
        self.delete_attachments()
        self.session = None
        self.session_tag = None
        self.usage = usage.ChatUsage()
        self.chat_id = uuid.uuid4().hex[:12]
        self.images = []
        self.parser = StreamParser()
        self._emit({"kind": "clear"})
        self._push_images()

    @pyqtSlot()
    def newChat(self):
        if self.runner.running:
            return
        self._reset_chat()
        self.push_state()

    def _attach_dir(self) -> Path:
        d = config.data_dir() / "attachments" / self.chat_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _push_images(self):
        self.imagesChanged.emit(json.dumps([{"id": i["id"], "name": i["name"], "thumb": i["thumb"]} for i in self.images]))

    def _add_image_bytes(self, name: str, data: bytes) -> bool:
        ext = Path(name).suffix.lower() or ".png"
        if ext not in IMAGE_EXT or len(self.images) >= MAX_IMAGES:
            return False
        iid = uuid.uuid4().hex[:8]
        safe = "".join(ch for ch in Path(name).stem if ch.isalnum() or ch in "-_")[:40] or "image"
        path = self._attach_dir() / f"{iid}_{safe}{ext}"
        path.write_bytes(data)
        thumb = _thumb(str(path))
        if not thumb:
            path.unlink(missing_ok=True)
            return False
        self.images.append({"id": iid, "name": name, "path": str(path), "thumb": thumb})
        return True

    @pyqtSlot()
    def addImagesDialog(self):
        if self.runner.running:
            return
        left = MAX_IMAGES - len(self.images)
        if left <= 0:
            self._emit({"kind": "notice", "text": f"Maximum {MAX_IMAGES} images."})
            return
        paths, _ = QFileDialog.getOpenFileNames(self.window, "Add images", "", "Images (*.png *.jpg *.jpeg *.webp *.gif)")
        refused = 0
        for p in paths:
            try:
                if not self._add_image_bytes(Path(p).name, Path(p).read_bytes()):
                    refused += 1
            except OSError:
                refused += 1
        if refused:
            self._emit({"kind": "notice", "text": f"{refused} image(s) not added (maximum {MAX_IMAGES}, png/jpg/webp/gif)."})
        self._push_images()

    @pyqtSlot(str, str, result=bool)
    def addImageData(self, name: str, data_url: str) -> bool:
        if self.runner.running:
            return False
        try:
            head, _, b64 = data_url.partition(",")
            data = base64.b64decode(b64)
        except Exception:
            return False
        if not Path(name).suffix:
            mime = head.split(";")[0].split("/")[-1]
            name = f"{name or 'pasted'}.{'jpg' if mime == 'jpeg' else mime}"
        ok = self._add_image_bytes(name, data)
        self._push_images()
        return ok

    @pyqtSlot(str)
    def removeImage(self, iid: str):
        if self.runner.running:
            return
        self.images = [i for i in self.images if i["id"] != iid]
        self._push_images()

    @pyqtSlot(str, result=str)
    def send(self, text: str) -> str:
        text = (text or "").strip()
        st = self._state()
        if self.runner.running:
            return "A request is already running."
        if self.server and self.server.busy:
            return "A request from a Power BI report panel is running. Wait until it finishes."
        if not st["ready"]:
            return " ".join(st["hints"])
        if not text:
            return "Write a request first."

        # The action (Question, Analyse, …) may have its own provider and model (Settings > Models used).
        pid, model = self.providers.for_mode(config.mode_of(text), st["ai"]["provider"], st["ai"]["model"])
        if pid != st["ai"]["provider"] or model != st["ai"]["model"]:
            problem = self.provider_problem(pid, model) or self.providers.team_problem(pid, model)
            if problem:
                return f"{config.FEATURED[config.mode_of(text)]['label']}: {problem}"
        if self.session and not (self.session_tag and self.session_tag[0] == pid
                                 and self.providers.same_conversation(pid, self.session_tag[1], model)):
            # A conversation is bound to the provider, and for non-Claude models to the model that wrote it.
            self.session = None
            self._emit({"kind": "notice", "text": "The AI provider or model changed: this request starts a new conversation."})
        prompt = text
        if self.images:
            lines = "\n".join(f"- {i['path']}" for i in self.images)
            prompt += ("\n\nReference images attached by the user (open each one with the Read tool and use them "
                       f"as described in the request, e.g. for style inspiration):\n{lines}")
        try:
            args, cwd, env, self.cost_known = self.run_setup(self.project, st["pbip"], self.session, pid, model,
                                                             extra_dirs=[str(self._attach_dir())])
        except Exception as e:  # noqa: BLE001
            return f"Could not prepare the request: {e}"
        self.session_tag = (pid, model)
        self.run_pid = pid

        self._emit({"kind": "user", "text": text, "images": [i["thumb"] for i in self.images]})
        self.images = []
        self._push_images()
        self.parser = StreamParser()
        self.got_result = False
        self.pending_usage = None
        self._err_tail = []
        self.started_at = time.time()
        try:
            self.runner.start(args, cwd, prompt, env)
        except Exception as e:  # noqa: BLE001
            self._emit({"kind": "error", "text": f"Could not start claude.exe: {e}"})
            self.push_state()
            return ""
        self._emit({"kind": "run_start", "provider": PROVIDERS[pid].label, "model": model,
                    "team": self.providers.team_summary(pid, model)})
        self.push_state()
        return ""

    @pyqtSlot()
    def stop(self):
        self.runner.stop()

    @pyqtSlot(str)
    def closeChoice(self, choice: str):
        """choice: quit | background | cancel, optionally suffixed with ':remember'."""
        name, _, flag = choice.partition(":")
        if self.close_handler:
            self.close_handler(name, flag == "remember")
        self.push_state()

    # ---------- runner callbacks ----------
    def _on_line(self, line: str):
        for ev in self.parser.feed(line):
            k = ev["kind"]
            if k == "text":
                self._dirty[ev["seg"]] = ev["text"]
                continue
            if k == "init":
                self.session = ev["session"]
            elif k == "result":
                self.got_result = True
                self.session = ev.get("session") or self.session
                # claude.exe prices every model as a Claude model: other providers use the prices of the settings.
                # claude.exe sends a `result` each time a background agent ends and once at the end, every one with
                # the usage of the whole run so far: the chat total is committed once, when the process ends.
                pid = self.run_pid or self.providers.active()
                raw = ev.pop("raw_usage", None) or {}
                metered = self.providers.run_usage()   # the router saw every request, sub-agents included
                if metered:
                    raw = {"modelUsage": metered}
                self.pending_usage = (pid, raw)
                preview = copy.deepcopy(self.usage)
                rows = preview.add(pid, PROVIDERS[pid].label, self.cost_known, raw, self.providers.current_roles)
                ev["usage"] = usage.summary(rows)
                ev["cost"] = ev["usage"]["cost"]
                ev["chat"] = preview.to_dict()
                self._flush_text()
            self._emit(ev)

    def _flush_text(self):
        if not self._dirty:
            return
        dirty, self._dirty = self._dirty, {}
        for seg, text in dirty.items():
            self._emit({"kind": "text", "seg": seg, "html": _markdown(text)})

    def _on_err(self, line: str):
        # Not shown while running: only kept to explain a failure at the end.
        if line.strip():
            self._err_tail = (self._err_tail + [line.strip()[:300]])[-3:]

    def _on_finished(self, code: int, stopped: bool):
        self._flush_text()
        if self.pending_usage:
            pid, raw = self.pending_usage
            self.pending_usage = None
            self.usage.add(pid, PROVIDERS[pid].label, self.cost_known, raw, self.providers.current_roles)
        self._emit({
            "kind": "end", "code": code, "stopped": stopped, "hadResult": self.got_result,
            "error": self._err_tail[-1] if self._err_tail else "",
            "elapsed": round(time.time() - self.started_at, 1),
        })
        self.push_state()
        self.runFinished.emit(code == 0 and not stopped)

    # ---------- settings ----------
    def token(self) -> str:
        return self.providers.key("claude_sub")

    def _settings_dict(self) -> dict:
        tok = self.token()
        return {
            "maxBudget": self.settings.get("max_budget"),
            "autoBackup": self.settings.get("auto_backup") != "0",
            "closeMode": self.settings.get("close_mode") or "ask",
            "notify": self.settings.get("notify") != "0",
            "hasToken": bool(tok),
            "tokenHint": (tok[:14] + "..." + tok[-4:]) if len(tok) > 24 else ("set" if tok else ""),
            "attachmentsDir": str(config.data_dir() / "attachments"),
            "attachmentsSize": self._attachments_size(),
            "version": VERSION,
        }

    def _attachments_size(self) -> int:
        d = config.data_dir() / "attachments"
        return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0

    @pyqtSlot(str, str, result=str)
    def setSetting(self, key: str, value: str) -> str:
        if key == "max_budget":
            value = value.strip().replace(",", ".")
            if value:
                try:
                    if float(value) <= 0:
                        raise ValueError
                except ValueError:
                    return "Enter a positive amount, e.g. 5"
        elif key == "close_mode":
            if value not in CLOSE_MODES:
                return "Unknown option."
        elif key in ("notify", "auto_backup"):
            value = "1" if value in ("1", "true") else "0"
        elif key == "tray_only":
            if self.tray_only()[1]:
                return f"Set by {config.SETTINGS_FILE} next to the app: change it there."
            value = "1" if value in ("1", "true") else "0"
        else:
            return "Unknown setting."
        self.settings.set(key, value)
        if key == "tray_only":
            self.trayModeChanged.emit(value == "1")
        self.push_state()
        return ""

    # ---------- AI provider ----------
    def _in_background(self, work):
        def run():
            try:
                ev = work()
            except Exception as e:  # noqa: BLE001
                ev = {"kind": "notice", "text": str(e)[:300]}
            self._asyncDone.emit(json.dumps(ev) if ev else "")
        threading.Thread(target=run, daemon=True).start()

    def _on_async(self, data: str):
        if data:
            self._emit(json.loads(data))
        self.push_state()

    def _load_models(self, pid: str, refresh: bool):
        try:
            n = len(self.providers.models(pid, refresh))
        except ProviderError as e:
            return {"kind": "notice", "text": f"{PROVIDERS[pid].label}: could not list the models ({e})."}
        return {"kind": "notice", "text": f"{PROVIDERS[pid].label}: {n} models available."} if refresh else None

    @pyqtSlot(str, result=str)
    def setProvider(self, pid: str) -> str:
        if pid not in PROVIDERS:
            return "Unknown provider."
        if self.runner.running:
            return "Wait until the request finishes."
        self.providers.set_active(pid)
        if pid != "claude_sub" and self.providers.key(pid) and not self.providers.cached_models(pid):
            self._in_background(lambda: self._load_models(pid, False))
        self.push_state()
        return ""

    @pyqtSlot(str, str, bool, result=str)
    def setProviderModel(self, pid: str, model: str, fast: bool) -> str:
        if pid not in PROVIDERS:
            return "Unknown provider."
        if self.runner.running:
            return "Wait until the request finishes."
        model = (model or "").strip()
        if len(model) > 200 or any(c.isspace() for c in model):
            return "This is not a model id."
        self.providers.set_model(pid, model, fast)
        self.push_state()
        return ""

    @pyqtSlot(str, str, str, result=str)
    def setAction(self, mode: str, pid: str, model: str) -> str:
        """Provider and main model of one action (request type); empty provider = the app's default choice."""
        if mode not in config.FEATURED:
            return "Unknown request type."
        if self.runner.running:
            return "Wait until the request finishes."
        err = self.providers.set_action(mode, pid, model)
        if not err:
            self.push_state()
        return err

    @pyqtSlot(str)
    def ensureModels(self, pid: str):
        """Loads a provider's model list in the background when the Models page needs it."""
        if pid in PROVIDERS and self.providers.key(pid) and not self.providers.cached_models(pid):
            self._in_background(lambda: self._load_models(pid, False))

    @pyqtSlot(str, str, str, result=str)
    def setTeam(self, role: str, pid: str, model: str) -> str:
        """Provider and model of one role (analyst, builder, docs); empty provider = same as the main model."""
        if self.runner.running:
            return "Wait until the request finishes."
        err = self.providers.set_team(role, pid, model)
        if not err:
            self.push_state()
        return err

    @pyqtSlot(str, str, str, str, result=str)
    def setPrice(self, pid: str, model: str, price_in: str, price_out: str) -> str:
        """Price in USD per 1M tokens of one model ("" or "*" = every other model) of a provider without known cost."""
        if pid not in PROVIDERS:
            return "Unknown provider."
        err = usage.set_price(pid, model, price_in, price_out)
        if not err:
            self.push_state()
        return err

    @pyqtSlot(str, str, result=str)
    def saveKey(self, pid: str, key: str) -> str:
        if pid not in PROVIDERS:
            return "Unknown provider."
        err = self.providers.save_key(pid, key)
        if err:
            return err
        if pid == "claude_sub":
            self.check_auth()
        else:
            self.testProvider(pid)
        self.push_state()
        return ""

    @pyqtSlot(str)
    def clearKey(self, pid: str):
        if pid not in PROVIDERS:
            return
        self.providers.clear_key(pid)
        if pid == "claude_sub":
            self.check_auth()
        self.push_state()

    @pyqtSlot(str)
    def refreshModels(self, pid: str):
        if pid in PROVIDERS:
            self._in_background(lambda: self._load_models(pid, True))

    @pyqtSlot(str)
    def testProvider(self, pid: str):
        if pid not in PROVIDERS:
            return
        if pid == "claude_sub":
            self.check_auth()
            return
        self.providers.set_status(pid, {"checking": True})
        self.push_state()

        def work():
            st = self.providers.check(pid)
            if st.get("ok"):
                self._load_models(pid, False)
            return {"kind": "notice", "text": f"{PROVIDERS[pid].label}: "
                                              + (st.get("detail") or "OK" if st.get("ok") else st.get("error", "failed"))}
        self._in_background(work)

    # Older UI names for the Claude subscription token.
    @pyqtSlot(str, result=str)
    def saveToken(self, token: str) -> str:
        return self.saveKey("claude_sub", token)

    @pyqtSlot()
    def clearToken(self):
        self.clearKey("claude_sub")

    @pyqtSlot()
    def detectClaudeExe(self):
        if self.runner.running:
            return
        found = config.detect_claude_exe()
        if found:
            self.claude_exe = found
            self.settings.set("claude_exe", found)
            self.check_auth()
        else:
            self._emit({"kind": "notice", "text": "claude.exe not found next to the app or in PATH."})
        self.push_state()

    @pyqtSlot()
    def repairKit(self):
        if self.runner.running:
            return
        self.claude_dir, self.kit_version = config.install_kit(force=True)
        ok = config.is_claude_dir(self.claude_dir)
        self._emit({"kind": "notice", "text": "Agents reinstalled." if ok else f"Repair failed: {self.kit_version}"})
        self.push_state()

    @pyqtSlot()
    def clearAttachments(self):
        if self.runner.running:
            return
        d = config.data_dir() / "attachments"
        for child in d.iterdir() if d.is_dir() else []:
            if child.name != self.chat_id:
                shutil.rmtree(child, ignore_errors=True)
        self._emit({"kind": "notice", "text": "Old attachments removed."})
        self.push_state()

    # ---------- report panel server ----------
    @pyqtSlot(bool)
    def setServerEnabled(self, on: bool):
        if not self.server:
            return
        self.settings.set("server_enabled", "1" if on else "0")
        if on:
            self.server.start()
        else:
            self.server.stop()
        self.push_state()

    @pyqtSlot()
    def showVisualFile(self):
        from app.server import visual_file
        f = visual_file()
        if f:
            subprocess.Popen(["explorer", "/select,", f])
        else:
            self._emit({"kind": "notice", "text": "PBI_Assistant.pbiviz was not found next to the app."})

    # ---------- sign-in (Claude subscription) ----------
    def check_auth(self):
        """Runs `claude auth status` in the background and publishes the result."""
        exe = self.claude_exe
        self.auth = {"checking": True}
        self.authChanged.emit(json.dumps(self.auth))
        if not config.is_claude_exe(exe):
            self.auth = {"loggedIn": None, "error": "claude.exe not found"}
            self.authChanged.emit(json.dumps(self.auth))
            return

        def work():
            info = self.providers.check("claude_sub", exe)
            self._authResult.emit(json.dumps(info))

        threading.Thread(target=work, daemon=True).start()

    def _on_auth(self, data: str):
        self.auth = json.loads(data)
        self.authChanged.emit(data)
        self.push_state()

    @pyqtSlot()
    def checkAuth(self):
        self.check_auth()

    @pyqtSlot()
    def loginBrowser(self):
        """Opens a console window running `claude auth login` (it opens the browser)."""
        if not config.is_claude_exe(self.claude_exe):
            self._emit({"kind": "notice", "text": "Select claude.exe first."})
            return
        create_new_console = 0x00000010
        try:
            subprocess.Popen([self.claude_exe, "auth", "login"], creationflags=create_new_console)
            self._emit({"kind": "notice", "text": "Finish the sign-in in the window that opened, then click Check again."})
        except OSError as e:
            self._emit({"kind": "notice", "text": f"Could not start sign-in: {e}"})
