"""Google Gemini with the user's own API key, through the app's local translator (app.proxy.gemini_proxy).

claude.exe talks to http://127.0.0.1:<port> with a secret for this app run only; the Gemini key stays in the app."""
from app.providers.base import Provider, http_json, mapped_models

API = "https://generativelanguage.googleapis.com/v1beta"


class Gemini(Provider):
    id = "gemini"
    label = "Google Gemini"
    key_placeholder = "AIza…"
    key_help = "An API key from aistudio.google.com/apikey."
    cost_known = False
    claude_models = False
    model_required = True
    note = ("The agents were written for Claude: with Gemini, building pages can be less reliable. "
            "Requests go through a small translator inside this app (this PC only).")

    def env(self, key, model, fast_model, ctx):
        proxy = ctx["proxy"]   # started by the provider manager
        env = {"ANTHROPIC_BASE_URL": proxy.url, "ANTHROPIC_AUTH_TOKEN": proxy.secret, "ANTHROPIC_API_KEY": ""}
        env.update(mapped_models(model, fast_model))
        return env

    def fetch_models(self, key):
        data = http_json(f"{API}/models?pageSize=1000", {"x-goog-api-key": key})
        out = []
        for m in data.get("models") or []:
            mid = (m.get("name") or "").removeprefix("models/")
            if "generateContent" in (m.get("supportedGenerationMethods") or []) and mid.startswith("gemini"):
                out.append({"id": mid, "label": m.get("displayName") or mid, "vision": True})
        out.sort(key=lambda m: m["id"], reverse=True)
        return out
