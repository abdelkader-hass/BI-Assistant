"""Turns Claude's stream-json lines into simple UI events.

UI events (dicts with "kind"):
  init        {session, model}
  status      {text}
  text_start  {seg}                 new assistant text bubble
  text        {seg, text}           full text of that bubble so far (markdown)
  tool        {id, parent, label, agent}   short name only, no details
  tool_result {id, error, detail?}       detail: why it failed (permission refused, script error)
  result      {ok, text, duration_ms, cost, tokens, session, turns, raw_usage}
"""
import json
import os
import re

MAX_DETAIL = 4000
MAX_RESULT = 6000


def _short(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n} more characters)"


def _base(p: str) -> str:
    return os.path.basename(p.rstrip("\\/")) if p else ""


AGENT_NAMES = {
    "pbi-onboard": "Project analysis",
    "pbi-analyst": "Analysing the request",
    "pbi-builder": "Building the dashboard",
    "pbi-docs": "Updating the documentation",
}

SCRIPT_NAMES = {
    "backup_pbip": "Backup of the project",
    "onboard_pbip": "Project status",
    "check_pbip": "Checking the report",
    "gen_docs": "Generating the documentation",
    "new_ids": "Preparing new items",
    "pbi_query": "Looking up the model",
    "pbi_write": "Writing to the project",
}


def step_label(name: str, inp: dict) -> tuple[str, bool]:
    """Short, user-facing name of an operation (never paths, commands or contents). Returns (label, is_agent)."""
    inp = inp or {}
    if name in ("Agent", "Task"):
        agent = inp.get("subagent_type") or ""
        return AGENT_NAMES.get(agent, "Assistant step"), True
    if name in ("Bash", "PowerShell"):
        m = re.search(r"tools[\\/](\w+)\.py", inp.get("command", ""))
        if m:
            return SCRIPT_NAMES.get(m.group(1), "Running a project tool"), False
        return "Running a command", False
    if name == "Read":
        return "Reading project files", False
    if name in ("Glob", "Grep"):
        return "Searching the project", False
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "Updating project files", False
    if name == "TodoWrite":
        return "Planning the work", False
    return "Working", False


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                if c.get("type") == "text":
                    parts.append(c.get("text", ""))
                elif c.get("type") == "image":
                    parts.append("[image]")
        return "\n".join(parts)
    return "" if content is None else str(content)


class StreamParser:
    def __init__(self):
        self.seg_counter = 0
        self.cur_seg = None          # segment id of the streaming top-level text block
        self.seg_text: dict[str, str] = {}
        self.streamed_msgs: set[str] = set()
        self.cur_msg = None
        self.session = None

    def _new_seg(self) -> str:
        self.seg_counter += 1
        seg = f"s{self.seg_counter}"
        self.seg_text[seg] = ""
        return seg

    def feed(self, line: str) -> list[dict]:
        line = line.strip()
        if not line:
            return []
        try:
            d = json.loads(line)
        except ValueError:
            return [{"kind": "status", "text": line[:200]}]
        t = d.get("type")
        parent = d.get("parent_tool_use_id")
        out: list[dict] = []

        if t == "system":
            st = d.get("subtype")
            if st == "init":
                self.session = d.get("session_id")
                out.append({"kind": "init", "session": self.session, "model": d.get("model", "")})
            elif st == "status" and d.get("status") == "requesting":
                out.append({"kind": "status", "text": "Thinking…"})
            elif st == "thinking_tokens":
                out.append({"kind": "status", "text": "Thinking…"})
            return out

        if t == "stream_event":
            if parent:
                return out
            e = d.get("event") or {}
            et = e.get("type")
            if et == "message_start":
                self.cur_msg = (e.get("message") or {}).get("id")
            elif et == "content_block_start":
                cb = e.get("content_block") or {}
                if cb.get("type") == "text":
                    self.cur_seg = self._new_seg()
                    if self.cur_msg:
                        self.streamed_msgs.add(self.cur_msg)
                    out.append({"kind": "text_start", "seg": self.cur_seg})
                elif cb.get("type") == "tool_use":
                    out.append({"kind": "status", "text": "Working…"})
            elif et == "content_block_delta":
                delta = e.get("delta") or {}
                if delta.get("type") == "text_delta" and self.cur_seg:
                    self.seg_text[self.cur_seg] += delta.get("text", "")
                    out.append({"kind": "text", "seg": self.cur_seg, "text": self.seg_text[self.cur_seg]})
            elif et == "content_block_stop":
                self.cur_seg = None
            return out

        if t == "assistant":
            msg = d.get("message") or {}
            mid = msg.get("id")
            for c in msg.get("content") or []:
                ct = c.get("type")
                if ct == "text" and not parent:
                    if mid in self.streamed_msgs:
                        continue  # already shown through deltas
                    seg = self._new_seg()
                    self.seg_text[seg] = c.get("text", "")
                    out.append({"kind": "text_start", "seg": seg})
                    out.append({"kind": "text", "seg": seg, "text": self.seg_text[seg]})
                elif ct == "tool_use":
                    label, is_agent = step_label(c.get("name", ""), c.get("input") or {})
                    out.append({"kind": "tool", "id": c.get("id"), "parent": parent,
                                "label": label, "agent": is_agent})
                    if not parent:
                        out.append({"kind": "status", "text": f"{label}…"})
            return out

        if t == "user":
            msg = d.get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        ev = {"kind": "tool_result", "id": c.get("tool_use_id"), "error": bool(c.get("is_error"))}
                        if ev["error"]:
                            # Why it failed (a refused permission, a script error): shown under the step.
                            ev["detail"] = _short(_result_text(c.get("content")).strip(), 300)
                        out.append(ev)
            return out

        if t == "result":
            self.session = d.get("session_id") or self.session
            usage = d.get("usage") or {}
            out.append({
                "tokens": sum(int(usage.get(k) or 0) for k in (
                    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
                "kind": "result",
                "ok": not d.get("is_error") and d.get("subtype") == "success",
                "subtype": d.get("subtype", ""),
                "text": d.get("result", "") if d.get("is_error") else "",
                "duration_ms": d.get("duration_ms", 0),
                "cost": d.get("total_cost_usd", 0),
                "turns": d.get("num_turns", 0),
                "session": self.session,
                # read by app.usage, then removed before the event reaches the UI
                "raw_usage": {"modelUsage": d.get("modelUsage"), "usage": usage,
                              "total_cost_usd": d.get("total_cost_usd", 0)},
            })
            return out
        return out
