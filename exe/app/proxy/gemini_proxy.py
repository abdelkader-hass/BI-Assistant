"""Anthropic Messages API -> Google Gemini (native generateContent API), for claude.exe.

claude.exe is started with ANTHROPIC_BASE_URL=http://127.0.0.1:<port> and ANTHROPIC_AUTH_TOKEN=<secret>. This server
translates each /v1/messages request to Gemini's streamGenerateContent, and Gemini's answer back to Anthropic
server-sent events (text blocks and tool_use blocks), so the agents, tools and permissions of Claude Code are unchanged.

- Listens on 127.0.0.1 only, on a random port, and answers only callers that present the secret of this app run.
- The Gemini key never leaves the app process: claude.exe only knows the secret.
- Gemini 3 needs the "thought signature" of each function call sent back in the next turns. Claude Code does not keep
  it, so it is stored here by tool_use id and put back when the conversation is replayed.
- Thinking blocks, cache_control and Anthropic server tools are dropped.
"""
import hmac
import json
import secrets
import threading
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

API = "https://generativelanguage.googleapis.com/v1beta"
MAX_BODY = 64 * 1024 * 1024
MAX_SIGS = 20000
SKIP_SIGNATURE = "skip_thought_signature_validator"   # Google's documented fallback when a signature is lost
STOP_REASONS = {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "MALFORMED_FUNCTION_CALL",
                "OTHER", "LANGUAGE", "IMAGE_SAFETY"}


class UpstreamError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------- request: Anthropic -> Gemini ----------------

def _schema_clean(s):
    """JSON Schema for parametersJsonSchema: only drop keys Gemini rejects at the root."""
    if isinstance(s, dict):
        return {k: _schema_clean(v) for k, v in s.items() if k not in ("$schema",)}
    if isinstance(s, list):
        return [_schema_clean(v) for v in s]
    return s


_KEEP = ("description", "title", "pattern", "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength")


def _schema_openapi(s) -> dict:
    """Fallback: JSON Schema -> the OpenAPI subset of Gemini's `parameters`."""
    if not isinstance(s, dict):
        return {"type": "STRING"}
    s = dict(s)
    if "const" in s:
        s["enum"] = [s.pop("const")]
    t = s.get("type")
    nullable = False
    if isinstance(t, list):
        nn = [x for x in t if x != "null"]
        nullable = len(nn) < len(t)
        t = nn[0] if nn else "string"
    out: dict = {k: s[k] for k in _KEEP if k in s}
    variants = s.get("anyOf") or s.get("oneOf")
    if variants and not t:
        nn = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
        nullable = nullable or len(nn) < len(variants)
        if len(nn) == 1:
            inner = _schema_openapi(nn[0])
            inner.update({k: v for k, v in out.items() if k not in inner})
            out = inner
        else:
            out["anyOf"] = [_schema_openapi(v) for v in nn]
    if "enum" in s:
        out["type"], out["enum"] = "STRING", [str(x) for x in s["enum"]]
    elif t == "object" or "properties" in s:
        props = {k: _schema_openapi(v) for k, v in (s.get("properties") or {}).items()}
        if props:
            out["type"], out["properties"] = "OBJECT", props
            req = [r for r in s.get("required") or [] if r in props]
            if req:
                out["required"] = req
        else:   # Gemini refuses an OBJECT without properties: a JSON text instead
            out["type"] = "STRING"
            out["description"] = (out.get("description", "") + " (JSON object as text)").strip()
    elif t == "array":
        out["type"], out["items"] = "ARRAY", _schema_openapi(s.get("items") or {})
    elif t:
        out["type"] = str(t).upper()
        if t == "string" and s.get("format") in ("enum", "date-time"):
            out["format"] = s["format"]
    if "type" not in out and "anyOf" not in out:
        out["type"] = "STRING"
    if nullable:
        out["nullable"] = True
    return out


def _tool_result(content) -> tuple[str, list[dict]]:
    if isinstance(content, str):
        return content, []
    texts, images = [], []
    for c in content or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            texts.append(c.get("text", ""))
        elif c.get("type") == "image":
            img = _image_part(c)
            if img:
                images.append(img)
    return "\n".join(texts), images


def _image_part(block: dict) -> dict | None:
    src = block.get("source") or {}
    if src.get("type") == "base64" and src.get("data"):
        return {"inlineData": {"mimeType": src.get("media_type") or "image/png", "data": src["data"]}}
    if src.get("type") == "url" and src.get("url"):
        return {"text": f"[image: {src['url']}]"}
    return None


def _needs_signature(model: str) -> bool:
    return not model.startswith(("gemini-1", "gemini-2"))


class GeminiProxy:
    def __init__(self, key_getter: Callable[[], str], models_getter: Callable[[], tuple[str, str]]):
        self.key_getter = key_getter
        self.models_getter = models_getter
        self.secret = secrets.token_urlsafe(32)
        self.httpd: ThreadingHTTPServer | None = None
        self.port = 0
        self._sigs: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()
        self.legacy_schema = False   # set when the API refuses parametersJsonSchema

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

    # ---------- thought signatures ----------
    def _keep_sig(self, tool_id: str, sig: str):
        with self._lock:
            self._sigs[tool_id] = sig
            while len(self._sigs) > MAX_SIGS:
                self._sigs.popitem(last=False)

    def _sig(self, tool_id: str) -> str:
        with self._lock:
            return self._sigs.get(tool_id, "")

    # ---------- translation ----------
    def model_for(self, requested: str) -> str:
        main, fast = self.models_getter()
        if requested.startswith("gemini"):
            return requested
        # claude.exe sometimes asks for a Claude model by name (small background tasks).
        return (fast or main) if "haiku" in requested.lower() else main

    def to_gemini(self, body: dict, model: str) -> dict:
        names: dict[str, str] = {}
        contents: list[dict] = []
        for msg in body.get("messages") or []:
            role = "model" if msg.get("role") == "assistant" else "user"
            blocks = msg.get("content")
            if isinstance(blocks, str):
                blocks = [{"type": "text", "text": blocks}]
            responses, parts, images = [], [], []
            first_call = True
            for b in blocks or []:
                t = b.get("type")
                if t == "text":
                    if b.get("text"):
                        parts.append({"text": b["text"]})
                elif t in ("image", "document"):
                    p = _image_part(b)
                    if p:
                        parts.append(p)
                elif t == "tool_use":
                    names[b.get("id", "")] = b.get("name", "")
                    part = {"functionCall": {"name": b.get("name", ""), "args": b.get("input") or {}}}
                    sig = self._sig(b.get("id", ""))
                    if sig:
                        part["thoughtSignature"] = sig
                    elif first_call and _needs_signature(model):
                        part["thoughtSignature"] = SKIP_SIGNATURE
                    first_call = False
                    parts.append(part)
                elif t == "tool_result":
                    text, imgs = _tool_result(b.get("content"))
                    resp = {"error": text or "error"} if b.get("is_error") else {"output": text}
                    responses.append({"functionResponse": {"name": names.get(b.get("tool_use_id", ""), "tool"),
                                                           "response": resp}})
                    images += imgs
                # thinking / redacted_thinking / server tools: not sent to Gemini
            parts = responses + parts + images    # function responses first, as Gemini expects
            if not parts:
                continue
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"] += parts
            else:
                contents.append({"role": role, "parts": parts})

        req: dict = {"contents": contents}
        system = body.get("system")
        if isinstance(system, list):
            system = "\n\n".join(s.get("text", "") for s in system if isinstance(s, dict))
        if system:
            req["systemInstruction"] = {"parts": [{"text": system}]}

        decls = []
        for tool in body.get("tools") or []:
            if "input_schema" not in tool or not tool.get("name"):
                continue   # Anthropic server tools (web search...) do not exist here
            d = {"name": tool["name"], "description": tool.get("description", "")[:8000]}
            schema = tool.get("input_schema") or {}
            if self.legacy_schema:
                if (schema.get("properties") or {}):
                    d["parameters"] = _schema_openapi(schema)
            else:
                d["parametersJsonSchema"] = _schema_clean(schema)
            decls.append(d)
        if decls:
            req["tools"] = [{"functionDeclarations": decls}]
            choice = body.get("tool_choice") or {}
            mode = {"auto": "AUTO", "any": "ANY", "tool": "ANY", "none": "NONE"}.get(choice.get("type"))
            if mode:
                fc = {"mode": mode}
                if choice.get("type") == "tool" and choice.get("name"):
                    fc["allowedFunctionNames"] = [choice["name"]]
                req["toolConfig"] = {"functionCallingConfig": fc}

        gen = {}
        if body.get("max_tokens"):
            gen["maxOutputTokens"] = int(body["max_tokens"])
        for a, g in (("temperature", "temperature"), ("top_p", "topP"), ("top_k", "topK")):
            if body.get(a) is not None:
                gen[g] = body[a]
        if body.get("stop_sequences"):
            gen["stopSequences"] = list(body["stop_sequences"])[:5]
        if gen:
            req["generationConfig"] = gen
        return req

    # ---------- upstream ----------
    def open_stream(self, model: str, payload: dict):
        key = self.key_getter()
        if not key:
            raise UpstreamError(401, "No Gemini API key is saved in PBI Assistant.")
        if not model:
            raise UpstreamError(400, "No Gemini model is chosen in PBI Assistant > Settings > AI provider.")
        req = urllib.request.Request(
            f"{API}/models/{model}:streamGenerateContent?alt=sse",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key, "User-Agent": "PBI-Assistant"},
            method="POST")
        try:
            return urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode("utf-8", errors="replace"))
                msg = (data[0] if isinstance(data, list) else data).get("error", {}).get("message", "")
            except Exception:  # noqa: BLE001
                msg = ""
            raise UpstreamError(e.code, msg or f"Gemini answered HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise UpstreamError(502, f"Cannot reach Gemini: {e.reason}") from None

    def request(self, body: dict):
        """Opens the Gemini stream (retrying once with the older schema format if needed)."""
        model = self.model_for(str(body.get("model") or ""))
        try:
            return model, self.open_stream(model, self.to_gemini(body, model))
        except UpstreamError as e:
            if e.status == 400 and not self.legacy_schema and "parameters" in e.message.lower() \
                    and "schema" in e.message.lower():
                self.legacy_schema = True
                return model, self.open_stream(model, self.to_gemini(body, model))
            raise

    def translate(self, resp, model: str):
        """Yields Anthropic stream events (name, data) for one Gemini SSE response."""
        msg_id = "msg_" + uuid.uuid4().hex[:24]
        yield "message_start", {"type": "message_start", "message": {
            "id": msg_id, "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}}
        idx, open_type, has_tool, wrote = -1, None, False, False
        finish, usage, blocked = "", {}, ""

        def close():
            nonlocal open_type
            if open_type:
                open_type = None
                return [("content_block_stop", {"type": "content_block_stop", "index": idx})]
            return []

        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                chunk = json.loads(line[5:].strip())
            except ValueError:
                continue
            usage = chunk.get("usageMetadata") or usage
            blocked = (chunk.get("promptFeedback") or {}).get("blockReason") or blocked
            cand = (chunk.get("candidates") or [{}])[0]
            finish = cand.get("finishReason") or finish
            for part in (cand.get("content") or {}).get("parts") or []:
                if part.get("thought"):
                    continue
                if "functionCall" in part:
                    yield from close()
                    fc = part["functionCall"]
                    tid = "toolu_" + uuid.uuid4().hex[:24]
                    if part.get("thoughtSignature"):
                        self._keep_sig(tid, part["thoughtSignature"])
                    idx += 1
                    has_tool = wrote = True
                    yield "content_block_start", {"type": "content_block_start", "index": idx, "content_block": {
                        "type": "tool_use", "id": tid, "name": fc.get("name", ""), "input": {}}}
                    yield "content_block_delta", {"type": "content_block_delta", "index": idx, "delta": {
                        "type": "input_json_delta", "partial_json": json.dumps(fc.get("args") or {})}}
                    yield "content_block_stop", {"type": "content_block_stop", "index": idx}
                elif part.get("text"):
                    if open_type != "text":
                        yield from close()
                        idx += 1
                        open_type = "text"
                        yield "content_block_start", {"type": "content_block_start", "index": idx,
                                                      "content_block": {"type": "text", "text": ""}}
                    wrote = True
                    yield "content_block_delta", {"type": "content_block_delta", "index": idx,
                                                  "delta": {"type": "text_delta", "text": part["text"]}}
        yield from close()
        if not wrote and (blocked or finish in STOP_REASONS):
            idx += 1
            yield "content_block_start", {"type": "content_block_start", "index": idx,
                                          "content_block": {"type": "text", "text": ""}}
            yield "content_block_delta", {"type": "content_block_delta", "index": idx, "delta": {
                "type": "text_delta", "text": f"[Gemini stopped the answer: {blocked or finish}]"}}
            yield "content_block_stop", {"type": "content_block_stop", "index": idx}
        stop = "tool_use" if has_tool else ("max_tokens" if finish == "MAX_TOKENS" else "end_turn")
        out_tokens = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
        yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                                "usage": {"input_tokens": int(usage.get("promptTokenCount") or 0),
                                          "output_tokens": out_tokens}}
        yield "message_stop", {"type": "message_stop"}


def collect(events) -> dict:
    """Builds a non-streamed Anthropic message from the stream events."""
    msg, blocks, partial = {}, [], {}
    for name, d in events:
        if name == "message_start":
            msg = d["message"]
        elif name == "content_block_start":
            blocks.append(dict(d["content_block"]))
            partial[d["index"]] = ""
        elif name == "content_block_delta":
            delta = d["delta"]
            if delta["type"] == "text_delta":
                blocks[d["index"]]["text"] += delta["text"]
            else:
                partial[d["index"]] += delta["partial_json"]
        elif name == "content_block_stop":
            b = blocks[d["index"]]
            if b["type"] == "tool_use":
                b["input"] = json.loads(partial[d["index"]] or "{}")
        elif name == "message_delta":
            msg["stop_reason"] = d["delta"]["stop_reason"]
            msg["usage"] = d["usage"]
    msg["content"] = blocks
    return msg


_ERROR_TYPES = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
                404: "not_found_error", 413: "request_too_large", 429: "rate_limit_error"}


def _handler(proxy: GeminiProxy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "PBIAssistantGemini"

        def log_message(self, *_):
            pass

        def _json(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, message: str):
            # Claude Code retries 429 and 529 (overloaded); Gemini's 500/503 become 529.
            code = 529 if status in (500, 502, 503, 504) else status
            etype = "overloaded_error" if code == 529 else _ERROR_TYPES.get(code, "api_error")
            self._json(code, {"type": "error", "error": {"type": etype, "message": message}})

        def _allowed(self) -> bool:
            if self.headers.get("Host", "") not in (f"127.0.0.1:{proxy.port}", f"localhost:{proxy.port}"):
                return False
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.lower().startswith("bearer ") else self.headers.get("x-api-key", "")
            return hmac.compare_digest(token.encode(), proxy.secret.encode())

        def do_GET(self):
            if not self._allowed():
                return self._error(401, "Unknown caller.")
            if self.path.split("?")[0] == "/v1/models":
                main, fast = proxy.models_getter()
                ids = [m for m in dict.fromkeys((main, fast)) if m]
                return self._json(200, {"data": [{"id": m, "type": "model", "display_name": m} for m in ids],
                                        "has_more": False})
            self._error(404, "Not found.")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self.close_connection = True
                return self._error(413, "Request too large.")
            raw = self.rfile.read(n) if n else b""
            if not self._allowed():
                return self._error(401, "Unknown caller.")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._error(400, "Invalid JSON.")
            path = self.path.split("?")[0]
            if path == "/v1/messages/count_tokens":
                return self._json(200, {"input_tokens": max(1, len(raw) // 4)})
            if path != "/v1/messages":
                return self._error(404, "Not found.")
            try:
                model, resp = proxy.request(body)
            except UpstreamError as e:
                return self._error(e.status, e.message)
            with resp:
                if not body.get("stream"):
                    try:
                        return self._json(200, collect(proxy.translate(resp, model)))
                    except Exception as e:  # noqa: BLE001
                        return self._error(502, f"Gemini answer could not be read: {e}")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    for name, data in proxy.translate(resp, model):
                        self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                except (OSError, ValueError) as e:
                    try:
                        err = {"type": "error", "error": {"type": "api_error", "message": f"Gemini stream: {e}"}}
                        self.wfile.write(f"event: error\ndata: {json.dumps(err)}\n\n".encode("utf-8"))
                    except OSError:
                        pass

    return Handler
