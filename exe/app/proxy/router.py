"""Local router between claude.exe and the AI providers: one process, several providers.

claude.exe always talks to http://127.0.0.1:<port> (ANTHROPIC_BASE_URL). Each request names a model; the router
looks at it and forwards the request to the right backend:

  pbia:role:<analyst|builder|docs>   an agent role: the agent files name it, the app's Team setting says which
                                     provider and model it runs on (set for each run with configure())
  pbia:<provider id>:<model>         a provider and model named directly
  anything else                      the main provider of the run (the model chosen in the app, resolved by claude.exe)

The router also meters every request it forwards (input, cache and output tokens per provider and model, read from
the answers), because claude.exe's own usage report does not include sub-agents that ran in the background.

Backends:
  anthropic    forwarded as is to api.anthropic.com with the saved API key (x-api-key)
  claude_sub   forwarded as is to api.anthropic.com with the subscription: the OAuth bearer claude.exe itself sends
               (browser sign-in) or the login token saved in the app
  openrouter   forwarded as is to openrouter.ai with the saved key (Bearer)
  gemini       translated by app.proxy.gemini_proxy (Anthropic messages <-> Gemini generateContent)

Forwarded requests keep their body (only the model is replaced) and stream their answer byte for byte, so prompt
caching and usage are untouched. Aliases (opus, sonnet, haiku, "") of the Claude backends are resolved with the
provider's /v1/models list (cached). The caller is checked with the secret of this app run, sent by claude.exe in
the X-PBIA-Secret header (ANTHROPIC_CUSTOM_HEADERS), so the OAuth bearer stays available for the subscription.
Keys never leave the app process.
"""
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from app.proxy import gemini_proxy

TAG = "pbia:"
ANTHROPIC = "https://api.anthropic.com"
OPENROUTER = "https://openrouter.ai/api"
MAX_BODY = 64 * 1024 * 1024
UPSTREAM_TIMEOUT = 600
MODELS_TTL = 600.0
SECRET_HEADER = "X-PBIA-Secret"
ALIASES = ("opus", "sonnet", "haiku")
# Request headers never forwarded (auth is set per backend; encoding/length are rebuilt).
DROP_REQ = {"host", "content-length", "connection", "accept-encoding", "authorization", "x-api-key",
            SECRET_HEADER.lower()}
DROP_RESP = {"transfer-encoding", "connection", "content-length", "content-encoding", "keep-alive"}


ROLE = "role"


def tag(pid: str, model: str) -> str:
    return "%s%s:%s" % (TAG, pid, model or "")


def role_tag(role: str) -> str:
    return "%s%s:%s" % (TAG, ROLE, role)


def parse_tag(model: str):
    """(provider id or "role", model or role name) of a tagged model string, else None."""
    if not (model or "").startswith(TAG):
        return None
    rest = model[len(TAG):]
    pid, _, m = rest.partition(":")
    return (pid, m) if pid else None


class RouteError(Exception):
    def __init__(self, status: int, message: str, etype: str = "invalid_request_error"):
        super().__init__(message)
        self.status, self.message, self.etype = status, message, etype


class Router:
    def __init__(self, key_getter: Callable[[str], str], gemini_models: Callable[[], tuple[str, str]]):
        self.key_getter = key_getter
        self.secret = secrets.token_urlsafe(32)
        self.httpd: ThreadingHTTPServer | None = None
        self.port = 0
        self.main = ""                      # provider of untagged models
        self.roles: dict[str, tuple[str, str]] = {}   # role -> (provider, model) for this run
        self._models: dict[str, tuple[float, list[str]]] = {}
        self._meter: dict[tuple[str, str], dict] = {}  # (provider, resolved model) -> tokens of this run
        self._lock = threading.Lock()
        self.gemini = gemini_proxy.GeminiProxy(lambda: key_getter("gemini"), gemini_models)   # backend only

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.httpd:
            httpd, self.httpd = self.httpd, None
            threading.Thread(target=lambda: (httpd.shutdown(), httpd.server_close()), daemon=True).start()

    def configure(self, main: str, roles: dict[str, tuple[str, str]]):
        """Called before each run: the main provider (untagged models) and what each role runs on. Resets the meter."""
        with self._lock:
            self.main = main
            self.roles = dict(roles)
            self._meter = {}

    # ---------- usage meter ----------
    def _count(self, pid: str, model: str, usage: dict, final: bool):
        """Adds the usage of one answer: input and cache tokens come with message_start, the output count with the
        last message_delta (final=True) or a non-streamed message."""
        if not isinstance(usage, dict):
            return
        with self._lock:
            row = self._meter.setdefault((pid, model), {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "calls": 0})
            if not final:
                row["calls"] += 1
                row["input"] += int(usage.get("input_tokens") or 0)
                row["cacheRead"] += int(usage.get("cache_read_input_tokens") or 0)
                row["cacheWrite"] += int(usage.get("cache_creation_input_tokens") or 0)
            else:
                row["output"] += int(usage.get("output_tokens") or 0)

    def take_usage(self) -> dict:
        """What this run used so far, shaped like claude.exe's `modelUsage` ({tag: {inputTokens, ...}})."""
        with self._lock:
            return {tag(pid, model): {"inputTokens": r["input"], "outputTokens": r["output"],
                                      "cacheReadInputTokens": r["cacheRead"], "cacheCreationInputTokens": r["cacheWrite"],
                                      "calls": r["calls"], "costUSD": 0}
                    for (pid, model), r in self._meter.items()}

    # ---------- routing ----------
    def route(self, model: str) -> tuple[str, str]:
        t = parse_tag(model)
        with self._lock:
            main, roles = self.main, dict(self.roles)
        if t and t[0] == ROLE:
            if t[1] not in roles:
                raise RouteError(400, "Unknown agent role: %s" % t[1])
            return roles[t[1]]
        if t:
            return t
        if not main:
            raise RouteError(400, "The router has no main provider (no request is running).")
        return main, model or ""

    def upstream_headers(self, pid: str, incoming, hdrs: dict | None = None) -> dict:
        """Headers of the forwarded request: the caller's, minus auth, plus the backend's auth."""
        out = {k: v for k, v in incoming.items() if k.lower() not in DROP_REQ}
        betas = [b.strip() for b in out.get("anthropic-beta", "").split(",") if b.strip()]
        if pid == "anthropic":
            key = self.key_getter("anthropic")
            if not key:
                raise RouteError(401, "No Claude API key saved in PBI Assistant.", "authentication_error")
            out["x-api-key"] = key
            betas = [b for b in betas if not b.startswith("oauth-")]
        elif pid == "claude_sub":
            auth = incoming.get("Authorization", "")
            saved = self.key_getter("claude_sub")
            if auth.lower().startswith("bearer sk-ant-oat"):
                out["Authorization"] = auth
            elif saved:
                out["Authorization"] = "Bearer " + saved
            else:
                raise RouteError(401, "Claude is not signed in (no subscription token reached the router).",
                                 "authentication_error")
            if not any(b.startswith("oauth-") for b in betas):
                betas.append("oauth-2025-04-20")
        elif pid == "openrouter":
            key = self.key_getter("openrouter")
            if not key:
                raise RouteError(401, "No OpenRouter key saved in PBI Assistant.", "authentication_error")
            out["Authorization"] = "Bearer " + key
            betas = [b for b in betas if not b.startswith("oauth-")]
        else:
            raise RouteError(400, "Unknown provider in the model tag: %s" % pid)
        if betas:
            out["anthropic-beta"] = ",".join(betas)
        else:
            out.pop("anthropic-beta", None)
        out.setdefault("anthropic-version", "2023-06-01")
        out["Content-Type"] = "application/json"
        if hdrs:
            out.update(hdrs)
        return out

    def resolve_model(self, pid: str, model: str, headers: dict) -> str:
        """Concrete model id for the Claude backends: aliases and "" are looked up in /v1/models."""
        if pid not in ("anthropic", "claude_sub"):
            return model
        if model and model not in ALIASES:
            return model
        want = model or "sonnet"
        ids = self.model_ids(pid, headers)
        for mid in ids:   # newest first
            if want in mid:
                return mid
        return model or want

    def model_ids(self, pid: str, headers: dict) -> list[str]:
        with self._lock:
            hit = self._models.get(pid)
        if hit and time.time() - hit[0] < MODELS_TTL:
            return hit[1]
        req = urllib.request.Request(ANTHROPIC + "/v1/models?limit=100",
                                     headers={k: v for k, v in headers.items() if k != "Content-Type"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            ids = [m["id"] for m in data.get("data") or [] if m.get("id")]
        except Exception:  # noqa: BLE001
            ids = []
        with self._lock:
            self._models[pid] = (time.time(), ids)
        return ids

    def forward(self, pid: str, path: str, body: dict, incoming):
        """Opens the upstream response (an http.client.HTTPResponse, or an HTTPError with the error body).
        Returns (response, resolved model)."""
        headers = self.upstream_headers(pid, incoming)
        base = OPENROUTER if pid == "openrouter" else ANTHROPIC
        body = dict(body)
        model = body.get("model") or ""
        if "model" in body:
            model = body["model"] = self.resolve_model(pid, body["model"], headers)
        raw = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base + path, data=raw, headers=headers, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT), model
        except urllib.error.HTTPError as e:
            return e, model
        except urllib.error.URLError as e:
            raise RouteError(502, "Cannot reach %s: %s" % (base, e.reason), "api_error") from None


def _scan_sse(router: Router, meter: tuple, buf: bytes) -> bytes:
    """Reads the usage out of the `data:` lines of a streamed answer; returns the incomplete tail to keep."""
    while True:
        i = buf.find(b"\n")
        if i < 0:
            return buf[-65536:]
        line, buf = buf[:i].strip(), buf[i + 1:]
        if not line.startswith(b"data:"):
            continue
        try:
            d = json.loads(line[5:].strip())
        except ValueError:
            continue
        t = d.get("type")
        if t == "message_start":
            router._count(meter[0], meter[1], (d.get("message") or {}).get("usage"), False)
        elif t == "message_delta":
            router._count(meter[0], meter[1], d.get("usage"), True)


def _handler(router: Router):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "PBIAssistantRouter"

        def log_message(self, *_):
            pass

        def _json(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, message: str, etype: str = "api_error"):
            self._json(status, {"type": "error", "error": {"type": etype, "message": message}})

        def _allowed(self) -> bool:
            if self.headers.get("Host", "") not in (f"127.0.0.1:{router.port}", f"localhost:{router.port}"):
                return False
            given = self.headers.get(SECRET_HEADER, "")
            if not given:
                auth = self.headers.get("Authorization", "")
                given = auth[7:] if auth.lower().startswith("bearer ") else self.headers.get("x-api-key", "")
            return hmac.compare_digest(given.encode(), router.secret.encode())

        def do_GET(self):
            if not self._allowed():
                return self._error(401, "Unknown caller.", "authentication_error")
            if self.path.split("?")[0] == "/v1/models":
                with router._lock:
                    ids = [role_tag(r) for r in router.roles]
                return self._json(200, {"data": [{"id": m, "type": "model", "display_name": m} for m in ids],
                                        "has_more": False})
            self._error(404, "Not found.", "not_found_error")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self.close_connection = True
                return self._error(413, "Request too large.", "invalid_request_error")
            raw = self.rfile.read(n) if n else b""
            if not self._allowed():
                return self._error(401, "Unknown caller.", "authentication_error")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._error(400, "Invalid JSON.", "invalid_request_error")
            path = self.path.split("?")[0]
            if path not in ("/v1/messages", "/v1/messages/count_tokens"):
                return self._error(404, "Not found.", "not_found_error")
            try:
                pid, model = router.route(str(body.get("model") or ""))
                if pid == "gemini":
                    return self._gemini(path, body, model)
                if path.endswith("count_tokens") and pid == "openrouter":
                    return self._json(200, {"input_tokens": max(1, len(raw) // 4)})
                body["model"] = model
                resp, resolved = router.forward(pid, self.path, body, self.headers)
            except RouteError as e:
                return self._error(e.status, e.message, e.etype)
            except Exception as e:  # noqa: BLE001
                return self._error(502, "Router: %s" % e)
            self._relay(resp, None if path.endswith("count_tokens") else (pid, resolved))

        def _relay(self, resp, meter):
            """Copies the upstream answer (status, headers, body) to claude.exe, streaming as it arrives, and
            meters its usage (meter = (provider, model), or None)."""
            status = resp.code if hasattr(resp, "code") else resp.status
            headers = resp.headers
            ctype = headers.get("Content-Type", "application/json")
            streaming = "text/event-stream" in ctype
            self.send_response(status)
            for k, v in headers.items():
                if k.lower() not in DROP_RESP and k.lower() != "content-type":
                    self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            try:
                if not streaming:
                    data = resp.read()
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    if meter and status == 200:
                        try:
                            u = json.loads(data).get("usage") or {}
                            router._count(meter[0], meter[1], u, False)
                            router._count(meter[0], meter[1], u, True)
                        except ValueError:
                            pass
                    return
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                tail = b""
                while True:
                    chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if meter:
                        tail = _scan_sse(router, meter, tail + chunk)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass

        def _gemini(self, path: str, body: dict, model: str):
            g = router.gemini
            if path.endswith("count_tokens"):
                return self._json(200, {"input_tokens": max(1, len(json.dumps(body)) // 4)})
            if model:
                body["model"] = model
            try:
                model, resp = g.request(body)
            except gemini_proxy.UpstreamError as e:
                code = 529 if e.status in (500, 502, 503, 504) else e.status
                return self._error(code, e.message, "overloaded_error" if code == 529 else "api_error")
            with resp:
                if not body.get("stream"):
                    try:
                        msg = gemini_proxy.collect(g.translate(resp, model))
                    except Exception as e:  # noqa: BLE001
                        return self._error(502, "Gemini answer could not be read: %s" % e)
                    router._count("gemini", model, msg.get("usage"), False)
                    router._count("gemini", model, msg.get("usage"), True)
                    return self._json(200, msg)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    for name, data in g.translate(resp, model):
                        self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        if name == "message_start":
                            router._count("gemini", model, (data.get("message") or {}).get("usage"), False)
                        elif name == "message_delta":
                            router._count("gemini", model, data.get("usage"), True)
                except (OSError, ValueError) as e:
                    try:
                        err = {"type": "error", "error": {"type": "api_error", "message": f"Gemini stream: {e}"}}
                        self.wfile.write(f"event: error\ndata: {json.dumps(err)}\n\n".encode("utf-8"))
                    except OSError:
                        pass

    return Handler
