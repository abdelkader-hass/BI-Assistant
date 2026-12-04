"""Claude subscription: claude.exe signed in (browser) or a login token from `claude setup-token`."""
import json
import subprocess

from app.providers.base import Provider

CREATE_NO_WINDOW = 0x08000000


class ClaudeSubscription(Provider):
    id = "claude_sub"
    label = "Claude subscription"
    needs_key = False     # claude.exe may be signed in with the browser instead
    key_label = "Login token (OAuth)"
    key_placeholder = "sk-ant-oat01-…"
    key_prefix = "sk-ant-"
    key_help = ("Use this when claude.exe is not signed in on this PC. On a PC where Claude Code is signed in, run "
                "`claude setup-token` and paste the token (it starts with sk-ant-oat).")

    def check_key_format(self, key: str) -> str:
        if not key.startswith(self.key_prefix):
            return "This does not look like a Claude token (it should start with sk-ant-)."
        return ""

    def env(self, key, model, fast_model, ctx):
        return {"CLAUDE_CODE_OAUTH_TOKEN": key} if key else {}

    def fetch_models(self, key):
        return [{"id": "", "label": "Default (account model)"}, {"id": "opus", "label": "Opus (best quality)"},
                {"id": "sonnet", "label": "Sonnet (balanced)"}, {"id": "haiku", "label": "Haiku (fastest)"}]

    def check(self, key, ctx):
        """`claude auth status` with the saved token."""
        from app.engine.run import claude_env
        exe = ctx.get("claude_exe") or ""
        if not exe:
            return {"ok": None, "loggedIn": None, "error": "claude.exe not found"}
        try:
            r = subprocess.run([exe, "auth", "status"], capture_output=True, timeout=40,
                               env=claude_env(self.env(key, "", "", ctx)), creationflags=CREATE_NO_WINDOW)
            out = r.stdout.decode("utf-8", errors="replace")
            start = out.find("{")
            data = json.loads(out[start:]) if start >= 0 else {}
        except Exception as e:  # noqa: BLE001
            return {"ok": None, "loggedIn": None, "error": str(e)[:300]}
        if not data:
            return {"ok": False, "loggedIn": False,
                    "error": (out or r.stderr.decode("utf-8", "replace"))[:300]}
        ok = bool(data.get("loggedIn"))
        email = data.get("email", "")
        return {"ok": ok, "loggedIn": ok, "method": data.get("authMethod", ""), "email": email,
                "plan": data.get("subscriptionType", ""), "withToken": bool(key),
                "detail": (f"Signed in as {email}" if email else "Signed in") if ok else "",
                "error": "" if ok else "Not signed in"}
